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

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("executor_run.log", encoding="utf-8")
    ]
)
logger = logging.getLogger("LinkedInExecutor")

# Environment configuration
UPSTASH_REDIS_REST_URL = os.environ.get("UPSTASH_REDIS_REST_URL")
UPSTASH_REDIS_REST_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
LINKEDIN_LI_AT_COOKIE = os.environ.get("LINKEDIN_LI_AT_COOKIE")
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")
ACTION_ID_ENV = os.environ.get("ACTION_ID", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() in ("true", "1", "yes")
FAST_MODE = os.environ.get("FAST_MODE", "false").lower() in ("true", "1", "yes")


def get_redis_client() -> Redis:
    if not UPSTASH_REDIS_REST_URL or not UPSTASH_REDIS_REST_TOKEN:
        raise ValueError("Missing UPSTASH_REDIS_REST_URL or UPSTASH_REDIS_REST_TOKEN.")
    return Redis(url=UPSTASH_REDIS_REST_URL, token=UPSTASH_REDIS_REST_TOKEN)


def notify_slack(text: str, blocks: Optional[List[Dict[str, Any]]] = None):
    """Sends progress/completion alerts to Slack if SLACK_WEBHOOK_URL is set."""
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
    """Randomized delay to emulate human pace between interactions."""
    if FAST_MODE:
        duration = random.uniform(5, 12)
    else:
        duration = random.uniform(min_sec, max_sec)
    logger.info(f"⏳ Sleeping for {duration:.1f}s [{label}]...")
    time.sleep(duration)


def type_humanlike(page: Page, selector: str, text: str, delay_range: tuple = (20, 50)):
    """Simulates realistic, human-paced keyboard entry."""
    page.click(selector)
    time.sleep(random.uniform(0.3, 0.7))
    for char in text:
        page.keyboard.type(char, delay=random.randint(25, 60))
        if char in (' ', '.', ',', '!') and random.random() < 0.25: time.sleep(random.uniform(0.1, 0.3))


def find_target_action(redis: Redis) -> tuple[str, dict]:
    """Finds the action to execute, either via ACTION_ID or by querying Redis for latest APPROVED."""
    if ACTION_ID_ENV:
        raw_item = redis.get(ACTION_ID_ENV)
        if not raw_item:
            raise ValueError(f"Specified ACTION_ID '{ACTION_ID_ENV}' was not found in Redis.")
        data = json.loads(raw_item)
        return ACTION_ID_ENV, data

    # Fallback: scan recent action history list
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


def verify_authentication(page: Page):
    """Navigates to LinkedIn feed and verifies session cookie validity."""
    logger.info("Navigating to https://www.linkedin.com/feed/...")
    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=45000)
    human_sleep(3, 6, "initial feed load")

    current_url = page.url.lower()
    logger.info(f"Current URL after navigation: {current_url}")

    if "checkpoint" in current_url or "challenge" in current_url:
        page.screenshot(path="auth_checkpoint.png")
        raise RuntimeError("LinkedIn authentication triggered a security verification checkpoint/CAPTCHA.")

    if "login" in current_url or "authwall" in current_url:
        page.screenshot(path="auth_login_redirect.png")
        raise RuntimeError("LinkedIn rejected li_at session cookie (redirected to login/authwall).")

    # Check for feed interface
    try:
        page.wait_for_selector("nav.global-nav, div[data-view-name*='feed'], button:has-text('Start a post')", timeout=15000)
        logger.info("✅ Successfully authenticated and landed on LinkedIn Feed!")
    except Exception as e:
        logger.warning(f"Could not find primary feed selector ({e}), but URL is: {current_url}")


# ---------------------------------------------------------------------------
# ACTION 1: Post Generation
# ---------------------------------------------------------------------------
def execute_post_creation(page: Page, post_content: str, logs: List[str]):
    logger.info("--- [Action 1/4] Publishing Daily Thought Leadership Post ---")
    logs.append("Action 1 (Post): Initiated")

    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
    human_sleep(3, 5, "feed ready")

    # Selector for "Start a post" button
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
        # Fallback to general button search
        page.locator("button").filter(has_text="Start a post").first.click()

    human_sleep(2, 4, "wait for post modal")

    # Locate post editor textbox
    editor_selector = "div[role='textbox'][aria-label*='post'], div.editor-content div[role='textbox'], div.ql-editor"
    page.wait_for_selector(editor_selector, timeout=12000)
    logger.info("Found post editor modal. Typing post draft...")

    type_humanlike(page, editor_selector, post_content, delay_range=(15, 35))
    human_sleep(2, 4, "post content typed")

    post_btn_selector = "button.share-actions__primary-action, button:has-text('Post')"
    page.wait_for_selector(post_btn_selector, timeout=8000)

    if DRY_RUN:
        logger.info("[DRY RUN] Simulating post submission. Text was filled successfully. Canceling modal...")
        close_btn = page.locator("button[aria-label='Dismiss'], button[aria-label='Close']").first
        if close_btn.is_visible():
            close_btn.click()
            human_sleep(1, 2)
            discard_btn = page.locator("button:has-text('Discard')").first
            if discard_btn.is_visible():
                discard_btn.click()
        logs.append("Action 1 (Post): DRY RUN verified successfully")
    else:
        logger.info("Clicking primary 'Post' button...")
        page.click(post_btn_selector)
        human_sleep(4, 7, "post confirmation")
        logs.append("Action 1 (Post): Published successfully")
        logger.info("✅ Daily Post successfully published to LinkedIn!")

    # Interval delay before next action (5-15 mins in production, 10s in fast mode)
    human_sleep(300, 900, "post-to-repost interval")


# ---------------------------------------------------------------------------
# ACTION 2: Quote-Repost High-Value Content
# ---------------------------------------------------------------------------
def execute_quote_repost(page: Page, commentary: str, logs: List[str]):
    logger.info("--- [Action 2/4] Quote-Reposting High-Value Content ---")
    logs.append("Action 2 (Quote Repost): Initiated")

    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
    human_sleep(4, 7, "feed scrolling")

    # Scroll down slightly to ensure feed update containers are active
    page.evaluate("window.scrollBy(0, 700)")
    human_sleep(2, 4, "feed scrolled")

    # Look for the Repost button on a feed post
    repost_btn = page.locator("button[aria-label*='Repost'], button:has-text('Repost')").first
    if not repost_btn.is_visible():
        logger.warning("Could not find a visible Repost button in current view; scrolling further...")
        page.evaluate("window.scrollBy(0, 1000)")
        human_sleep(2, 4)
        repost_btn = page.locator("button[aria-label*='Repost'], button:has-text('Repost')").first

    if not repost_btn.is_visible():
        raise RuntimeError("Could not find any suitable post on the feed to quote-repost.")

    logger.info("Clicking Repost button...")
    repost_btn.click()
    human_sleep(2, 3, "wait for repost dropdown menu")

    # Click "Repost with your thoughts"
    quote_option = page.locator("div[role='button']:has-text('thoughts'), span:has-text('Repost with your thoughts'), div:has-text('Repost with your thoughts')").first
    if not quote_option.is_visible():
        quote_option = page.locator("text='Repost with your thoughts'").first

    logger.info("Selecting 'Repost with your thoughts'...")
    quote_option.click()
    human_sleep(2, 4, "wait for quote modal")

    # Type commentary in modal editor
    editor_selector = "div[role='textbox']"
    page.wait_for_selector(editor_selector, timeout=10000)
    type_humanlike(page, editor_selector, commentary, delay_range=(15, 35))
    human_sleep(2, 4, "quote commentary typed")

    post_btn_selector = "button.share-actions__primary-action, button:has-text('Post')"
    if DRY_RUN:
        logger.info("[DRY RUN] Simulating Quote Repost submission. Dismissing dialog...")
        dismiss = page.locator("button[aria-label='Dismiss'], button[aria-label='Close']").first
        if dismiss.is_visible():
            dismiss.click()
            human_sleep(1, 2)
            discard = page.locator("button:has-text('Discard')").first
            if discard.is_visible():
                discard.click()
        logs.append("Action 2 (Quote Repost): DRY RUN verified successfully")
    else:
        logger.info("Clicking Post to submit quote-repost...")
        page.click(post_btn_selector)
        human_sleep(4, 7, "quote-repost submission")
        logs.append("Action 2 (Quote Repost): Published successfully")
        logger.info("✅ High-value content successfully quote-reposted!")

    # Interval delay before next action (5-15 mins in production)
    human_sleep(300, 900, "repost-to-comments interval")


# ---------------------------------------------------------------------------
# ACTION 3: Auto-Commenting on Target Posts
# ---------------------------------------------------------------------------
def execute_comments(page: Page, comments: List[str], logs: List[str]):
    logger.info("--- [Action 3/4] Auto-Commenting on Target Posts ---")
    logs.append("Action 3 (Comments): Initiated")

    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
    human_sleep(4, 6, "feed ready for comments")

    for idx, comment_text in enumerate(comments[:3]):
        logger.info(f"Targeting post for Comment #{idx + 1}...")
        # Scroll down incrementally to locate a fresh post
        scroll_amount = 750 * (idx + 1)
        page.evaluate(f"window.scrollBy(0, {scroll_amount})")
        human_sleep(2, 4, f"scroll post #{idx + 1}")

        # Locate comment buttons on the page
        comment_buttons = page.locator("button[aria-label*='Comment'], button:has-text('Comment')")
        btn_count = comment_buttons.count()
        if btn_count <= idx:
            logger.warning(f"Could only find {btn_count} comment buttons; falling back to index 0.")
            target_btn = comment_buttons.first
        else:
            target_btn = comment_buttons.nth(idx)

        try:
            target_btn.scroll_into_view_if_needed(timeout=5000)
            target_btn.click()
            human_sleep(2, 3, "open comment field")

            # Look for comment input box in active post
            comment_input = page.locator("div.comments-comment-box__editor div[role='textbox'], div[role='textbox'][aria-label*='comment'], div.ql-editor[data-placeholder*='comment']").first
            comment_input.wait_for(state="visible", timeout=8000)

            logger.info(f"Typing Comment #{idx + 1}: '{comment_text[:40]}...'")
            comment_input.click()
            for ch in comment_text:
                page.keyboard.type(ch, delay=random.randint(15, 30))

            human_sleep(1.5, 3, "comment typed")

            submit_btn = page.locator("button.comments-comment-box__submit-button, button:has-text('Comment')").filter(has_text="Comment").first

            if DRY_RUN:
                logger.info(f"[DRY RUN] Comment #{idx + 1} simulated. Clearing text...")
                comment_input.fill("")
                logs.append(f"Action 3 (Comment #{idx + 1}): DRY RUN simulated")
            else:
                if submit_btn.is_visible() and submit_btn.is_enabled():
                    submit_btn.click()
                    human_sleep(3, 5, f"submit comment #{idx + 1}")
                    logs.append(f"Action 3 (Comment #{idx + 1}): Posted successfully")
                    logger.info(f"✅ Comment #{idx + 1} published!")
                else:
                    logger.warning(f"Submit button not clickable for comment #{idx + 1}")

        except Exception as comment_err:
            logger.error(f"Failed to post comment #{idx + 1}: {comment_err}")
            logs.append(f"Action 3 (Comment #{idx + 1}): Failed - {comment_err}")

        # Delay between comments (5-10 mins in production)
        if idx < 2:
            human_sleep(300, 600, f"inter-comment interval #{idx + 1}")

    # Delay before next action
    human_sleep(300, 900, "comments-to-connects interval")


# ---------------------------------------------------------------------------
# ACTION 4: Personalized Connection Requests
# ---------------------------------------------------------------------------
def execute_connection_requests(page: Page, connect_notes: List[str], logs: List[str]):
    logger.info("--- [Action 4/4] Sending Personalized Connection Requests ---")
    logs.append("Action 4 (Connects): Initiated")

    search_query = "cloud architect OR tech founder OR engineering manager"
    search_url = f"https://www.linkedin.com/search/results/people/?keywords={requests.utils.quote(search_query)}&origin=GLOBAL_SEARCH_HEADER"
    logger.info(f"Navigating to people search: {search_url}")
    page.goto(search_url, wait_until="domcontentloaded")
    human_sleep(4, 7, "search results loaded")

    for idx, raw_note in enumerate(connect_notes[:3]):
        # Ensure note does not exceed 300 characters
        note = raw_note.strip()
        if len(note) > 280:
            note = note[:277] + "..."

        logger.info(f"Finding prospect #{idx + 1} for connection request...")
        page.evaluate(f"window.scrollBy(0, {400 * (idx + 1)})")
        human_sleep(2, 3)

        # Find "Connect" buttons in search results
        connect_buttons = page.locator("button:has-text('Connect'), button[aria-label^='Invite']")
        count = connect_buttons.count()

        if count <= idx:
            logger.warning(f"Only {count} Connect buttons found. Checking fallback index.")
            target_btn = connect_buttons.first if count > 0 else None
        else:
            target_btn = connect_buttons.nth(idx)

        if not target_btn or not target_btn.is_visible():
            logger.warning(f"No available Connect button found for prospect #{idx + 1}; skipping.")
            logs.append(f"Action 4 (Connect #{idx + 1}): Skipped (no button)")
            continue

        try:
            target_btn.scroll_into_view_if_needed()
            target_btn.click()
            human_sleep(2, 3, "connect modal")

            # Check for "Add a note" button in invitation dialog
            add_note_btn = page.locator("button:has-text('Add a note'), button[aria-label='Add a note']").first
            if add_note_btn.is_visible():
                add_note_btn.click()
                human_sleep(1, 2, "note textarea visible")

                # Locate textarea
                note_textarea = page.locator("textarea[name='message'], textarea#custom-message, textarea").first
                note_textarea.wait_for(state="visible", timeout=6000)

                logger.info(f"Typing personalized note #{idx + 1} ({len(note)} chars)...")
                note_textarea.click()
                for ch in note:
                    page.keyboard.type(ch, delay=random.randint(15, 30))

                human_sleep(1.5, 3, "note entered")

            send_btn = page.locator("button:has-text('Send'), button[aria-label='Send invitation'], button[aria-label='Send now']").first

            if DRY_RUN:
                logger.info(f"[DRY RUN] Connection invite #{idx + 1} note simulated. Dismissing modal...")
                close_btn = page.locator("button[aria-label='Dismiss'], button[aria-label='Close']").first
                if close_btn.is_visible():
                    close_btn.click()
                logs.append(f"Action 4 (Connect #{idx + 1}): DRY RUN simulated")
            else:
                if send_btn.is_visible() and send_btn.is_enabled():
                    send_btn.click()
                    human_sleep(3, 5, "send invitation")
                    logs.append(f"Action 4 (Connect #{idx + 1}): Sent successfully")
                    logger.info(f"✅ Connection invite #{idx + 1} sent!")
                else:
                    logger.warning(f"Send invitation button not clickable for prospect #{idx + 1}")

        except Exception as conn_err:
            logger.error(f"Failed to send connection invite #{idx + 1}: {conn_err}")
            logs.append(f"Action 4 (Connect #{idx + 1}): Failed - {conn_err}")

        # Delay between connection requests (5-10 mins in production)
        if idx < 2:
            human_sleep(300, 600, f"inter-connect interval #{idx + 1}")


# ---------------------------------------------------------------------------
# MAIN RUNNER
# ---------------------------------------------------------------------------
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

    # Mark as EXECUTING in Redis
    action_record["status"] = "EXECUTING"
    action_record["execution_started_at"] = time.time()
    execution_logs: List[str] = action_record.get("execution_log", [])
    redis.set(action_id, json.dumps(action_record))

    notify_slack(f"▶️ *LinkedIn Runner Started* for `{action_id}` (Mode: {'DRY RUN' if DRY_RUN else 'LIVE'}).")

    with sync_playwright() as p:
        browser: Browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu"
            ]
        )

        context: BrowserContext = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
            locale="en-US",
            timezone_id="America/New_York"
        )

        # Mask automation properties
        context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")

        # Inject session cookie
        context.add_cookies([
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

        page = context.new_page()

        try:
            # Step 0: Authenticate
            verify_authentication(page)

            # Step 1: Create and Publish Daily Post
            if post_text:
                execute_post_creation(page, post_text, execution_logs)

            # Step 2: Quote-Repost High-Value Content
            if quote_text:
                execute_quote_repost(page, quote_text, execution_logs)

            # Step 3: Auto-Comment on Target Posts
            if comments:
                execute_comments(page, comments, execution_logs)

            # Step 4: Send Connection Requests
            if connects:
                execute_connection_requests(page, connects, execution_logs)

            # Finalize Redis state
            action_record["status"] = "EXECUTED"
            action_record["execution_completed_at"] = time.time()
            action_record["execution_log"] = execution_logs
            redis.set(action_id, json.dumps(action_record))

            success_msg = f"🎉 *LinkedIn Daily Automation Completed Successfully!*\n• Action: `{action_id}`\n• All 4 daily actions finished."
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
            browser.close()


if __name__ == "__main__":
    run()
