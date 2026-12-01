import os
import sys
import json
import time
import random
import logging
import traceback
from typing import Optional, Dict, Any, List
import requests
from upstash_redis import Redis
from playwright.sync_api import sync_playwright, Page, BrowserContext, Browser

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("executor_run.log", encoding="utf-8")
    ]
)
logger = logging.getLogger("LinkedInExecutor")

UPSTASH_REDIS_REST_URL = os.environ.get("UPSTASH_REDIS_REST_URL")
UPSTASH_REDIS_REST_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
LINKEDIN_LI_AT_COOKIE = os.environ.get("LINKEDIN_LI_AT_COOKIE")
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
ACTION_ID_ENV = os.environ.get("ACTION_ID", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() in ("true", "1", "yes")
FAST_MODE = os.environ.get("FAST_MODE", "false").lower() in ("true", "1", "yes")


def get_redis_client() -> Redis:
    if not UPSTASH_REDIS_REST_URL or not UPSTASH_REDIS_REST_TOKEN:
        raise ValueError("Missing UPSTASH_REDIS_REST_URL or UPSTASH_REDIS_REST_TOKEN.")
    return Redis(url=UPSTASH_REDIS_REST_URL, token=UPSTASH_REDIS_REST_TOKEN)


def notify_slack(text: str, blocks: Optional[List[Dict[str, Any]]] = None):
    if not SLACK_WEBHOOK_URL:
        return
    try:
        payload = {"text": text}
        if blocks:
            payload["blocks"] = blocks
        requests.post(SLACK_WEBHOOK_URL, json=payload, timeout=8)
    except Exception as e:
        logger.warning(f"Failed to send Slack notification: {e}")


def human_sleep(min_sec: float, max_sec: float, label: str = "delay"):
    if FAST_MODE:
        duration = random.uniform(5, 12)
    else:
        duration = random.uniform(min_sec, max_sec)
    logger.info(f"⏳ Sleeping for {duration:.1f}s [{label}]...")
    time.sleep(duration)


def type_humanlike(page: Page, selector: str, text: str, delay_range: tuple = (25, 60)):
    page.click(selector)
    time.sleep(random.uniform(0.4, 0.8))
    for char in text:
        page.keyboard.type(char, delay=random.randint(delay_range[0], delay_range[1]))
        if char in (' ', '.', ',', '!', '?', '\n') and random.random() < 0.25:
            time.sleep(random.uniform(0.12, 0.35))


def generate_contextual_comment(post_text: str, fallback_comment: str) -> str:
    """Uses Gemini API to read the actual live feed post text and generate a 100% relevant, context-aware comment."""
    if not GEMINI_API_KEY or not post_text or len(post_text.strip()) < 30:
        return fallback_comment

    prompt = f"""Read this real LinkedIn post from a tech professional's feed:
\"\"\"
{post_text[:600]}
\"\"\"
Write a natural, thoughtful, 2-3 sentence insightful comment (under 50 words) directly reacting to their points.
Add a constructive perspective or ask a smart question.
CRITICAL: Do NOT write generic praise like "Great post!". Write as a knowledgeable Cloud Architect/Peer. Return ONLY the comment text without quotation marks."""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={GEMINI_API_KEY}"
    try:
        resp = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=12)
        if resp.status_code == 200:
            gen_comment = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip(' "\'\n')
            if len(gen_comment) > 20:
                logger.info(f"✨ AI generated context-aware comment: '{gen_comment[:60]}...'")
                return gen_comment
    except Exception as ex:
        logger.warning(f"Could not generate contextual comment: {ex}")

    return fallback_comment


def generate_contextual_note(lead_name: str, lead_headline: str, fallback_note: str) -> str:
    """Uses Gemini API to generate a personalized connection request note for a specific person."""
    if not GEMINI_API_KEY or not lead_name:
        return fallback_note

    clean_name = lead_name.split()[0]  # First name
    prompt = f"""Write a personalized, warm LinkedIn connection invite note strictly UNDER 250 characters for {clean_name} ({lead_headline}).
Reference their specific domain or engineering focus naturally.
Be polite and professional. Return ONLY the note without quotation marks."""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={GEMINI_API_KEY}"
    try:
        resp = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=10)
        if resp.status_code == 200:
            gen_note = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip(' "\'\n')
            if 15 < len(gen_note) <= 280:
                logger.info(f"✨ AI generated personalized note for {clean_name}: '{gen_note[:50]}...'")
                return gen_note
    except Exception as ex:
        logger.warning(f"Could not generate contextual note: {ex}")

    return fallback_note.replace("[Name]", clean_name)


def find_target_action(redis: Redis) -> tuple[str, dict]:
    if ACTION_ID_ENV:
        raw_item = redis.get(ACTION_ID_ENV)
        if not raw_item:
            raise ValueError(f"Specified ACTION_ID '{ACTION_ID_ENV}' was not found in Redis.")
        return ACTION_ID_ENV, json.loads(raw_item)

    logger.info("ACTION_ID not specified in env; checking 'linkedin_actions_history' queue...")
    recent_ids = redis.lrange("linkedin_actions_history", 0, 20) or []
    for aid in recent_ids:
        raw = redis.get(aid)
        if raw:
            item = json.loads(raw)
            if item.get("status") == "APPROVED":
                logger.info(f"Found approved action in queue: {aid}")
                return aid, item

    raise ValueError("No action with status 'APPROVED' found to execute.")


def verify_authentication(page: Page, redis: Optional[Redis] = None):
    logger.info("Navigating to https://www.linkedin.com/login to initialize base cookies...")
    page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=45000)
    human_sleep(2, 3, "base cookies")
    if LINKEDIN_LI_AT_COOKIE:
        page.context.add_cookies([
            {
                "name": "li_at",
                "value": LINKEDIN_LI_AT_COOKIE,
                "domain": ".linkedin.com",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "sameSite": "None"
            }
        ])
    logger.info("Navigating to https://www.linkedin.com/feed/...")
    try:
        page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=45000)
    except Exception as nav_err:
        if "ERR_TOO_MANY_REDIRECTS" in str(nav_err):
            if redis:
                redis.set("linkedin_session_status", "expired")
            notify_slack("🚨 *LinkedIn `li_at` Cookie Expired / Rejected (Redirect Loop)!* Please paste a fresh `li_at` cookie at https://linkdlen-auto-arwet.vercel.app")
            raise RuntimeError("LinkedIn rejected li_at cookie (ERR_TOO_MANY_REDIRECTS). Please paste a fresh li_at cookie in the dashboard.") from nav_err
        raise
    human_sleep(3, 6, "initial feed load")

    current_url = page.url.lower()
    logger.info(f"Current URL after navigation: {current_url}")

    if "checkpoint" in current_url or "challenge" in current_url:
        page.screenshot(path="auth_checkpoint.png")
        if redis:
            redis.set("linkedin_session_status", "expired")
        notify_slack("🚨 *LinkedIn Checkpoint / Verification Required!* Re-link your `li_at` cookie at https://linkdlen-auto-arwet.vercel.app")
        raise RuntimeError("LinkedIn authentication triggered a security verification checkpoint/CAPTCHA.")

    if "login" in current_url or "authwall" in current_url:
        page.screenshot(path="auth_login_redirect.png")
        if redis:
            redis.set("linkedin_session_status", "expired")
        notify_slack("🚨 *LinkedIn `li_at` Cookie Expired!* Please paste a fresh cookie in the dashboard: https://linkdlen-auto-arwet.vercel.app")
        raise RuntimeError("LinkedIn rejected li_at session cookie (redirected to login/authwall).")

    if redis:
        redis.set("linkedin_session_status", "active")
        try:
            name_el = page.locator("div.feed-identity-module__actor-meta a, div.profile-card-name, a[data-control-name='identity_profile_photo'] + div a").first
            headline_el = page.locator("div.feed-identity-module__actor-meta p, p.identity-headline").first
            p_name = name_el.inner_text(timeout=4000).strip() if name_el.count() > 0 else ""
            p_headline = headline_el.inner_text(timeout=4000).strip() if headline_el.count() > 0 else ""
            if p_name:
                redis.set("linkedin_profile_info", json.dumps({"name": p_name, "headline": p_headline}))
                logger.info(f"Saved LinkedIn profile info to Redis: {p_name}")
        except Exception as prof_err:
            logger.debug(f"Could not extract LinkedIn profile info from feed: {prof_err}")

    try:
        page.wait_for_selector("nav.global-nav, div[data-view-name*='feed'], button:has-text('Start a post')", timeout=15000)
        logger.info("✅ Successfully authenticated and landed on LinkedIn Feed!")
    except Exception as e:
        logger.warning(f"Could not find primary feed selector ({e}), but URL is: {current_url}")


# ACTION 1: Post Generation
def execute_post_creation(page: Page, post_content: str, logs: List[str], dry_run: bool = False):
    logger.info("--- [Action 1/4] Publishing Daily Thought Leadership Post ---")
    logs.append("Action 1 (Post): Initiated")

    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
    human_sleep(3, 5, "feed ready")

    start_post_selectors = [
        "button.share-box-feed-entry__trigger",
        "button:has-text('Start a post')",
        "div.share-box-feed-entry__top-bar button"
    ]

    clicked = False
    for sel in start_post_selectors:
        if page.is_visible(sel):
            logger.info(f"Clicking 'Start a post' trigger: {sel}")
            page.click(sel)
            clicked = True
            break

    if not clicked:
        try:
            page.locator("button").filter(has_text="Start a post").first.click(timeout=8000)
        except Exception:
            logger.info("Trigger button not found; opening post composer via ?shareActive=true...")
            page.goto("https://www.linkedin.com/feed/?shareActive=true", wait_until="domcontentloaded", timeout=30000)

    human_sleep(2, 4, "wait for post modal")

    editor_selector = "div[role='textbox'][aria-label*='post'], div.editor-content div[role='textbox'], div.ql-editor, div[role='textbox'][contenteditable='true'], div[contenteditable='true']"
    page.wait_for_selector(editor_selector, timeout=12000)
    logger.info("Found post editor modal. Typing post draft with human-like pace...")

    type_humanlike(page, editor_selector, post_content, delay_range=(15, 35))
    human_sleep(2, 4, "post content typed")

    post_btn_selector = "button.share-actions__primary-action, button:has-text('Post')"
    page.wait_for_selector(post_btn_selector, timeout=8000)

    if dry_run:
        logger.info("[DRY RUN] Simulating post submission. Text was filled successfully. Canceling modal...")
        close_btn = page.locator("button[aria-label='Dismiss'], button[aria-label='Close']").first
        if close_btn.is_visible():
            close_btn.click()
            human_sleep(1, 2)
            discard_btn = page.locator("button:has-text('Discard')").first
            if discard_btn.is_visible():
                discard_btn.click()
        logs.append(f"Action 1 (Post): DRY RUN verified successfully | Content: \"{content[:120]}...\"")
    else:
        logger.info("Clicking primary 'Post' button...")
        page.click(post_btn_selector)
        human_sleep(4, 7, "post confirmation")
        logs.append(f"Action 1 (Post): Published successfully | Content: \"{content[:180]}{'...' if len(content) > 180 else ''}\"")
        logger.info("✅ Daily Post successfully published to LinkedIn!")

    human_sleep(180, 400, "post-to-repost interval")


# ACTION 2: Quote-Repost High-Value Content
def execute_quote_repost(page: Page, commentary: str, logs: List[str], target_post_url: str = "", dry_run: bool = False):
    logger.info("--- [Action 2/4] Quote-Reposting High-Value Content ---")
    logs.append(f"Action 2 (Quote Repost): Initiated{' (Target URL: ' + target_post_url + ')' if target_post_url else ''}")

    if target_post_url and "linkedin.com" in target_post_url:
        logger.info(f"Navigating directly to targeted quote post: {target_post_url}")
        page.goto(target_post_url, wait_until="domcontentloaded")
        human_sleep(4, 6, "target post loaded")
    else:
        page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
        human_sleep(4, 7, "feed scrolling")
        page.evaluate("window.scrollBy(0, 700)")
        human_sleep(2, 4, "feed scrolled")

    repost_btn = page.locator("button[aria-label*='Repost'], button:has-text('Repost')").first
    if not repost_btn.is_visible():
        page.evaluate("window.scrollBy(0, 800)")
        human_sleep(2, 4)
        repost_btn = page.locator("button[aria-label*='Repost'], button:has-text('Repost')").first

    if not repost_btn.is_visible():
        logger.warning("Could not find Repost button on target. Skipping quote-repost gracefully.")
        logs.append("Action 2 (Quote Repost): Skipped - Repost button not available on target post")
        return

    try:
        post_container = repost_btn.locator("xpath=ancestor::div[contains(@class, 'feed-shared-update-v2') or @data-urn][1]")
        if post_container.count() > 0:
            post_text_el = post_container.locator("div.feed-shared-update-v2__description, span.break-words").first
            if post_text_el.count() > 0:
                extracted_text = post_text_el.inner_text(timeout=3000).strip()
                if len(extracted_text) >= 30:
                    logger.info("Generating context-aware quote-repost commentary from target post...")
                    commentary = generate_context_aware_comment(extracted_text, fallback=commentary)
    except Exception as ctx_err:
        logger.debug(f"Could not extract post text for quote-repost context: {ctx_err}")

    logger.info("Clicking Repost button...")
    repost_btn.click()
    human_sleep(2, 3, "wait for repost dropdown menu")

    quote_option = page.locator(
        "div[role='button']:has-text('thoughts'), button:has-text('thoughts'), "
        "[role='menuitem']:has-text('thoughts'), li:has-text('thoughts'), "
        "span:has-text('Repost with your thoughts')"
    ).first
    try:
        quote_option.wait_for(state="visible", timeout=5000)
    except Exception:
        logger.warning("Could not find 'Repost with your thoughts' option after clicking Repost. Skipping quote-repost gracefully.")
        logs.append("Action 2 (Quote Repost): Skipped - 'Repost with your thoughts' option not found")
        return

    logger.info("Selecting 'Repost with your thoughts'...")
    quote_option.click()
    human_sleep(2, 4, "wait for quote modal")

    editor_selector = "div[role='textbox']"
    page.wait_for_selector(editor_selector, timeout=10000)
    type_humanlike(page, editor_selector, commentary, delay_range=(15, 35))
    human_sleep(2, 4, "quote commentary typed")

    post_btn_selector = "button.share-actions__primary-action, button:has-text('Post')"
    if dry_run:
        logger.info("[DRY RUN] Simulating Quote Repost submission. Dismissing dialog...")
        dismiss = page.locator("button[aria-label='Dismiss'], button[aria-label='Close']").first
        if dismiss.is_visible():
            dismiss.click()
            human_sleep(1, 2)
            discard = page.locator("button:has-text('Discard')").first
            if discard.is_visible():
                discard.click()
        logs.append(f"Action 2 (Quote Repost): DRY RUN verified successfully | Commentary: \"{commentary[:120]}...\"")
    else:
        logger.info("Clicking Post to submit quote-repost...")
        page.click(post_btn_selector)
        human_sleep(4, 7, "quote-repost submission")
        logs.append(f"Action 2 (Quote Repost): Published successfully | Commentary: \"{commentary[:180]}{'...' if len(commentary) > 180 else ''}\"")
        logger.info("✅ High-value content successfully quote-reposted!")

    human_sleep(180, 450, "repost-to-comments interval")


# ACTION 3: Context-Aware Auto-Commenting on Target Posts
def execute_comments(page: Page, comments: List[str], logs: List[str], comment_strategy: str = "dynamic", cooldown_sec: int = 400, target_post_url: str = "", dry_run: bool = False, max_comments: int = 3, redis: Optional[Redis] = None):
    logger.info(f"--- [Action 3/4] Auto-Commenting on Target Posts (Strategy: {comment_strategy}, Max: {max_comments}) ---")
    logs.append(f"Action 3 (Comments): Initiated (Strategy: {comment_strategy})")

    commented_urns = []
    if redis:
        try:
            raw_urns = redis.get("linkedin_commented_urns")
            commented_urns = json.loads(raw_urns) if raw_urns else []
        except Exception:
            commented_urns = []

    # If user provided a specific post URL, prioritize direct engagement on that URL!
    if target_post_url and "linkedin.com" in target_post_url:
        logger.info(f"Directing Comment to targeted post URL: {target_post_url}")
        page.goto(target_post_url, wait_until="domcontentloaded")
        human_sleep(4, 6, "targeted post loaded")

        post_text = ""
        try:
            author_card = page.locator("div.feed-shared-update-v2, main, div.update-components-text").first
            if author_card.is_visible():
                post_text = author_card.inner_text()
        except Exception:
            pass

        comment_text = generate_contextual_comment(post_text, comments[0]) if comment_strategy == "dynamic" else comments[0]

        try:
            comment_btn = page.locator("button[aria-label*='Comment'], button:has-text('Comment')").first
            if comment_btn.is_visible():
                comment_btn.click()
                human_sleep(2, 3)

            comment_input = page.locator("div.comments-comment-box__editor div[role='textbox'], div[role='textbox'][aria-label*='comment'], div.ql-editor[data-placeholder*='comment']").first
            comment_input.wait_for(state="visible", timeout=8000)

            logger.info(f"Typing direct comment: '{comment_text[:45]}...'")
            type_humanlike(page, "div.comments-comment-box__editor div[role='textbox']", comment_text, delay_range=(15, 30))
            human_sleep(1.5, 3)

            submit_btn = page.locator("button.comments-comment-box__submit-button, button:has-text('Comment')").filter(has_text="Comment").first
            if dry_run:
                logger.info("[DRY RUN] Direct comment simulated on target URL.")
                comment_input.fill("")
                logs.append(f"Action 3 (Comment): DRY RUN simulated on targeted post")
            else:
                if submit_btn.is_visible() and submit_btn.is_enabled():
                    submit_btn.click()
                    human_sleep(3, 5)
                    logs.append("Action 3 (Comment): Direct comment successfully published on target post URL")
                    logger.info("✅ Direct comment posted to target URL!")
        except Exception as e:
            logger.error(f"Failed direct comment: {e}")
            logs.append(f"Action 3 (Comment): Direct comment failed - {e}")
        return

    # Fallback: Feed scrolling comments
    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
    human_sleep(4, 6, "feed ready for comments")

    for idx, fallback_comment in enumerate(comments[:max_comments]):
        logger.info(f"Targeting post for Comment #{idx + 1}...")
        scroll_amount = 800 * (idx + 1)
        page.evaluate(f"window.scrollBy(0, {scroll_amount})")
        human_sleep(2, 4, f"scroll post #{idx + 1}")

        post_elements = page.locator("div.feed-shared-update-v2, div[data-urn*='activity']")
        post_urn = ""
        real_post_text = ""
        if post_elements.count() > idx:
            try:
                post_urn = post_elements.nth(idx).get_attribute("data-urn") or ""
                if post_urn and post_urn in commented_urns:
                    logger.info(f"⏭️ Skipping already-commented post URN: {post_urn}")
                    logs.append(f"Action 3 (Comment #{idx + 1}): Skipped duplicate URN {post_urn}")
                    continue
                real_post_text = post_elements.nth(idx).inner_text()
            except Exception:
                pass

        if comment_strategy == "dynamic":
            actual_comment_text = generate_contextual_comment(real_post_text, fallback_comment)
        else:
            actual_comment_text = fallback_comment

        comment_buttons = page.locator("button[aria-label*='Comment'], button:has-text('Comment')")
        btn_count = comment_buttons.count()
        target_btn = comment_buttons.nth(idx) if btn_count > idx else comment_buttons.first

        try:
            target_btn.scroll_into_view_if_needed(timeout=5000)
            target_btn.click()
            human_sleep(2, 3, "open comment field")

            comment_input = page.locator("div.comments-comment-box__editor div[role='textbox'], div[role='textbox'][aria-label*='comment'], div.ql-editor[data-placeholder*='comment']").first
            comment_input.wait_for(state="visible", timeout=8000)

            logger.info(f"Typing Comment #{idx + 1}: '{actual_comment_text[:45]}...'")
            type_humanlike(page, "div.comments-comment-box__editor div[role='textbox']", actual_comment_text, delay_range=(15, 30))
            human_sleep(1.5, 3, "comment typed")

            submit_btn = page.locator("button.comments-comment-box__submit-button, button:has-text('Comment')").filter(has_text="Comment").first

            if dry_run:
                logger.info(f"[DRY RUN] Comment #{idx + 1} simulated. Clearing text...")
                comment_input.fill("")
                logs.append(f"Action 3 (Comment #{idx + 1}): DRY RUN simulated | Comment: \"{comment_text[:120]}...\"")
            else:
                if submit_btn.is_visible() and submit_btn.is_enabled():
                    submit_btn.click()
                    human_sleep(3, 5, f"submit comment #{idx + 1}")
                    logs.append(f"Action 3 (Comment #{idx + 1}): Published ({'Contextual AI' if comment_strategy == 'dynamic' else 'Pre-drafted'}) | Comment: \"{comment_text[:180]}{'...' if len(comment_text) > 180 else ''}\"")
                    logger.info(f"✅ Comment #{idx + 1} published!")
                    if redis and post_urn:
                        try:
                            commented_urns.append(post_urn)
                            redis.set("linkedin_commented_urns", json.dumps(commented_urns[-500:]))
                        except Exception:
                            pass

        except Exception as comment_err:
            logger.error(f"Failed to post comment #{idx + 1}: {comment_err}")
            logs.append(f"Action 3 (Comment #{idx + 1}): Failed - {comment_err}")

        if idx < (max_comments - 1):
            pause_time = min(cooldown_sec, 600)
            human_sleep(pause_time * 0.8, pause_time * 1.2, f"inter-comment interval #{idx + 1}")

    pause_time = min(cooldown_sec, 900)
    human_sleep(pause_time * 0.8, pause_time * 1.2, "comments-to-connects interval")


# ACTION 4: Contextual Personalized Connection Requests
def execute_connection_requests(page: Page, connect_notes: List[str], logs: List[str], search_query: str = "cloud architect OR tech founder OR engineering manager", cooldown_sec: int = 400, dry_run: bool = False, max_connects: int = 3, redis: Optional[Redis] = None):
    logger.info(f"--- [Action 4/4] Sending Personalized Connection Requests (Target: {search_query}, Max: {max_connects}) ---")
    logs.append(f"Action 4 (Connects): Initiated with query '{search_query}' (Cap: {max_connects})")

    search_url = f"https://www.linkedin.com/search/results/people/?keywords={requests.utils.quote(search_query)}&origin=GLOBAL_SEARCH_HEADER"
    logger.info(f"Navigating to targeted people search: {search_url}")
    page.goto(search_url, wait_until="domcontentloaded")
    human_sleep(4, 7, "search results loaded")

    for idx, fallback_note in enumerate(connect_notes[:max_connects]):
        logger.info(f"Finding prospect #{idx + 1} for connection request...")
        page.evaluate(f"window.scrollBy(0, {400 * (idx + 1)})")
        human_sleep(2, 3)

        # Extract prospect name & title to write genuine personalized invite
        lead_cards = page.locator("li.reusable-search__result-container, div.entity-result")
        lead_name = ""
        lead_title = ""
        if lead_cards.count() > idx:
            try:
                card_text = lead_cards.nth(idx).inner_text()
                lines = [l.strip() for l in card_text.splitlines() if l.strip()]
                if lines:
                    lead_name = lines[0]
                if len(lines) > 1:
                    lead_title = lines[1]
            except Exception:
                pass

        # Anti-Duplicate De-duplication CRM check
        if redis and lead_name:
            try:
                raw_crm = redis.get("linkedin_prospect_crm")
                crm_list = json.loads(raw_crm) if raw_crm else []
                existing_names = {l.get("name", "").strip().lower() for l in crm_list if l.get("name")}
                if lead_name.strip().lower() in existing_names:
                    logger.info(f"Prospect '{lead_name}' already contacted in CRM; skipping to prevent duplicate outreach.")
                    logs.append(f"Action 4 (Connect #{idx + 1}): Skipped duplicate '{lead_name}'")
                    continue
            except Exception as e:
                logger.warning(f"CRM duplicate check warning: {e}")

        # Generate on-the-fly personalized invite note referencing their real name & title
        actual_note = generate_contextual_note(lead_name, lead_title, fallback_note)
        if len(actual_note) > 280:
            actual_note = actual_note[:277] + "..."

        connect_buttons = page.locator("button:has-text('Connect'), button[aria-label^='Invite']")
        count = connect_buttons.count()
        target_btn = connect_buttons.nth(idx) if count > idx else (connect_buttons.first if count > 0 else None)

        if not target_btn or not target_btn.is_visible():
            logger.warning(f"No available Connect button found for prospect #{idx + 1}; skipping.")
            logs.append(f"Action 4 (Connect #{idx + 1}): Skipped (no button)")
            continue

        try:
            target_btn.scroll_into_view_if_needed()
            target_btn.click()
            human_sleep(2, 3, "connect modal")

            add_note_btn = page.locator("button:has-text('Add a note'), button[aria-label='Add a note']").first
            if add_note_btn.is_visible():
                add_note_btn.click()
                human_sleep(1, 2, "note textarea visible")

                note_textarea = page.locator("textarea[name='message'], textarea#custom-message, textarea").first
                note_textarea.wait_for(state="visible", timeout=6000)

                logger.info(f"Typing personalized note for '{lead_name or 'Lead'}' ({len(actual_note)} chars)...")
                type_humanlike(page, "textarea[name='message'], textarea#custom-message, textarea", actual_note, delay_range=(15, 30))
                human_sleep(1.5, 3, "note entered")

            send_btn = page.locator("button:has-text('Send'), button[aria-label='Send invitation'], button[aria-label='Send now']").first

            if dry_run:
                logger.info(f"[DRY RUN] Connection invite #{idx + 1} note simulated. Dismissing modal...")
                close_btn = page.locator("button[aria-label='Dismiss'], button[aria-label='Close']").first
                if close_btn.is_visible():
                    close_btn.click()
                logs.append(f"Action 4 (Connect #{idx + 1}): DRY RUN simulated for {lead_name} | Note: \"{note_text[:100]}...\"")
            else:
                if send_btn.is_visible() and send_btn.is_enabled():
                    send_btn.click()
                    human_sleep(3, 5, "send invitation")
                    logs.append(f"Action 4 (Connect #{idx + 1}): Sent to {lead_name} | Note: \"{note_text[:150]}{'...' if len(note_text) > 150 else ''}\"")

                    # Record in CRM
                    if redis and lead_name:
                        try:
                            raw_crm = redis.get("linkedin_prospect_crm")
                            crm_list = json.loads(raw_crm) if raw_crm else []
                            crm_list.insert(0, {
                                "name": lead_name,
                                "headline": lead_title or search_query,
                                "note": actual_note,
                                "date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                                "status": "Invited"
                            })
                            redis.set("linkedin_prospect_crm", json.dumps(crm_list[:200]))
                        except Exception as e:
                            logger.warning(f"CRM record error: {e}")
                    logger.info(f"✅ Connection invite #{idx + 1} sent to {lead_name}!")

        except Exception as conn_err:
            logger.error(f"Failed to send connection invite #{idx + 1}: {conn_err}")
            logs.append(f"Action 4 (Connect #{idx + 1}): Failed - {conn_err}")

        if idx < (max_connects - 1):
            human_sleep(cooldown_sec * 0.7, cooldown_sec * 1.2, f"inter-connect interval #{idx + 1}")


def run():
    logger.info("==================================================")
    logger.info("🚀 LinkedIn Automation Playwright Runner Starting")
    logger.info(f"Mode: {'DRY RUN' if DRY_RUN else 'PRODUCTION'} | Speed: {'FAST' if FAST_MODE else 'STANDARD'}")
    logger.info("==================================================")

    if not LINKEDIN_LI_AT_COOKIE:
        raise ValueError("Missing LINKEDIN_LI_AT_COOKIE secret. Cannot authenticate with LinkedIn.")

    redis = get_redis_client()
    action_id, action_record = find_target_action(redis)
    logger.info(f"Target Action ID: {action_id}")

    content_data = action_record.get("data", {})
    post_text = content_data.get("post", "")
    quote_text = content_data.get("quote_repost", "")
    comments = content_data.get("comments", [])
    connects = content_data.get("connects", [])

    action_record["status"] = "EXECUTING"
    action_record["execution_started_at"] = time.time()
    execution_logs: List[str] = action_record.get("execution_log", [])
    redis.set(action_id, json.dumps(action_record))

    notify_slack(f"▶️ *LinkedIn Runner Started* for `{action_id}` (Mode: {'DRY RUN' if DRY_RUN else 'LIVE'}).")

    with sync_playwright() as p:
        proxy_server = os.environ.get("PROXY_SERVER", "").strip()
        proxy_user = os.environ.get("PROXY_USERNAME", "").strip()
        proxy_pass = os.environ.get("PROXY_PASSWORD", "").strip()
        launch_kwargs: Dict[str, Any] = {
            "headless": (os.name != "nt"),
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu"
            ]
        }
        if proxy_server:
            proxy_cfg: Dict[str, str] = {"server": proxy_server}
            if proxy_user:
                proxy_cfg["username"] = proxy_user
            if proxy_pass:
                proxy_cfg["password"] = proxy_pass
            launch_kwargs["proxy"] = proxy_cfg
            logger.info(f"Using Residential Proxy: {proxy_server}")

        user_data_dir = os.path.join(os.path.expanduser("~"), ".linkedin_auto_chrome_profile")
        os.makedirs(user_data_dir, exist_ok=True)
        logger.info(f"Using persistent Chrome profile at: {user_data_dir}")

        persistent_kwargs = {
            **launch_kwargs,
            "viewport": {"width": 1280, "height": 800},
            "locale": "en-US",
        }
        try:
            context: BrowserContext = p.chromium.launch_persistent_context(
                user_data_dir, channel="chrome", **persistent_kwargs
            )
        except Exception:
            context: BrowserContext = p.chromium.launch_persistent_context(
                user_data_dir, **persistent_kwargs
            )

        context.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        window.chrome = { runtime: {}, app: {}, cs: {} };
        Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
        Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
        """)

        # Fetch stealth configuration & active lead persona from Redis
        raw_stealth = redis.get("linkedin_stealth_settings")
        stealth_settings = json.loads(raw_stealth) if raw_stealth else {}
        cooldown_mins = int(stealth_settings.get("cooldown_mins", 10))
        cooldown_sec = cooldown_mins * 60
        comment_strategy = stealth_settings.get("comment_strategy", "dynamic")
        safety_tier = stealth_settings.get("safety_tier", "growth")

        # Configure dynamic safety caps based on chosen safety tier
        if safety_tier == "warmup":
            max_comments = 1
            max_connects = 3
            cooldown_sec = max(cooldown_sec, 600)  # at least 10m pause
        elif safety_tier == "power":
            max_comments = 3
            max_connects = 8
            cooldown_sec = max(cooldown_sec, 180)  # at least 3m pause
        else:  # growth tier
            max_comments = 3
            max_connects = 5
            cooldown_sec = max(cooldown_sec, 300)  # at least 5m pause

        raw_persona = redis.get("linkedin_selected_persona")
        selected_persona = raw_persona.decode("utf-8") if isinstance(raw_persona, bytes) else (raw_persona or "Cloud Founders")

        persona_map = {
            "Cloud Founders": "Cloud Founder OR AWS Hero OR Serverless Founder OR Cloud Architect",
            "DevOps Leads": "Head of DevOps OR DevOps Lead OR Platform Engineering Lead OR SRE Manager",
            "CTOs & VPs": "CTO OR VP of Engineering OR Chief Technology Officer"
        }
        
        # Check for user-defined custom keywords in Redis
        raw_custom_kw = redis.get("linkedin_custom_keywords")
        custom_keywords = raw_custom_kw.decode("utf-8") if isinstance(raw_custom_kw, bytes) else (raw_custom_kw or "").strip()

        if custom_keywords:
            if custom_keywords.startswith("{"):
                try:
                    kw_data = json.loads(custom_keywords)
                    compiled = kw_data.get("compiled_query")
                    if not compiled and kw_data.get("keywords_list"):
                        compiled = " OR ".join([f'"{k}"' if " " in k else k for k in kw_data["keywords_list"]])
                    search_query = compiled or persona_map.get(selected_persona, "cloud architect OR tech founder")
                except Exception:
                    search_query = custom_keywords
            else:
                search_query = custom_keywords
            logger.info(f"Targeting Custom User Query: '{search_query}'")
        else:
            search_query = persona_map.get(selected_persona, "cloud architect OR tech founder OR engineering manager")

        # Execution flags & Target Post URL
        is_dry_run = DRY_RUN or bool(action_record.get("dry_run", False))
        target_post_url = action_record.get("target_post_url", "").strip()

        enabled_actions = action_record.get("enabled_actions", {"post": True, "quote_repost": True, "comments": True, "connects": True})
        logger.info(f"Targeting Persona: {selected_persona} (Query: '{search_query}')")
        logger.info(f"Safety Tier: {safety_tier.upper()} | Cooldown: {cooldown_sec // 60}m | Mode: {'DRY RUN SIMULATION' if is_dry_run else 'LIVE'}")
        if target_post_url:
            logger.info(f"Direct Target Post URL provided: {target_post_url}")
        logger.info(f"Enabled Actions Map: {enabled_actions}")

        page = context.new_page()

        try:
            verify_authentication(page, redis=redis)

            if post_text and enabled_actions.get("post", True):
                execute_post_creation(page, post_text, execution_logs, dry_run=is_dry_run)
            else:
                logger.info("Post creation skipped (disabled by user or empty).")
                execution_logs.append("Action 1 (Post): Skipped by user toggle")

            if quote_text and enabled_actions.get("quote_repost", True):
                execute_quote_repost(page, quote_text, execution_logs, target_post_url=target_post_url, dry_run=is_dry_run)
            else:
                logger.info("Quote-repost skipped (disabled by user or empty).")
                execution_logs.append("Action 2 (Quote Repost): Skipped by user toggle")

            if comments and enabled_actions.get("comments", True):
                execute_comments(page, comments, execution_logs, comment_strategy=comment_strategy, cooldown_sec=cooldown_sec, target_post_url=target_post_url, dry_run=is_dry_run, max_comments=max_comments, redis=redis)
            else:
                logger.info("Comments skipped (disabled by user or empty).")
                execution_logs.append("Action 3 (Comments): Skipped by user toggle")

            if connects and enabled_actions.get("connects", True):
                execute_connection_requests(page, connects, execution_logs, search_query=search_query, cooldown_sec=cooldown_sec, dry_run=is_dry_run, max_connects=max_connects, redis=redis)
            else:
                logger.info("Connect notes skipped (disabled by user or empty).")
                execution_logs.append("Action 4 (Connects): Skipped by user toggle")

            action_record["status"] = "EXECUTED"
            action_record["execution_completed_at"] = time.time()
            action_record["execution_log"] = execution_logs
            redis.set(action_id, json.dumps(action_record))

            success_msg = f"🎉 *LinkedIn Daily Automation Completed Successfully!*\n• Action: `{action_id}`\n• All 4 daily actions finished with context-aware comments and personalized notes."
            logger.info(success_msg)
            notify_slack(success_msg)

        except Exception as e:
            error_trace = traceback.format_exc()
            logger.critical(f"FATAL EXECUTOR ERROR: {e}\n{error_trace}")
            try:
                page.screenshot(path=f"failure_{int(time.time())}.png")
            except Exception:
                pass

            action_record["status"] = "FAILED"
            action_record["error"] = str(e)
            action_record["traceback"] = error_trace
            action_record["execution_log"] = execution_logs
            redis.set(action_id, json.dumps(action_record))

            failure_msg = f"🚨 *LinkedIn Automation FAILED for `{action_id}`*\n*Error:* `{str(e)}`"
            notify_slack(failure_msg)
            raise e

        finally:
            context.close()


if __name__ == "__main__":
    try:
        run()
    except Exception as e:
        logger.exception(f"❌ Fatal runner error: {e}")
        sys.exit(1)
