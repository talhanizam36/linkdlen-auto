import os
import json
import time
import uuid
import logging
from http.server import BaseHTTPRequestHandler
import requests
from upstash_redis import Redis

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
UPSTASH_REDIS_REST_URL = os.environ.get("UPSTASH_REDIS_REST_URL")
UPSTASH_REDIS_REST_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")
CRON_SECRET = os.environ.get("CRON_SECRET")


GH_PAT = os.environ.get("GH_PAT")
GH_REPO = os.environ.get("GH_REPO", "talhanizam36/linkdlen-auto")

def trigger_github_workflow(action_id: str) -> dict:
    if not GH_PAT or not GH_REPO:
        logger.warning("Missing GH_PAT or GH_REPO; skipping auto-pilot GitHub Actions trigger.")
        return {}
    url = f"https://api.github.com/repos/{GH_REPO}/dispatches"
    headers = {
        "Authorization": f"Bearer {GH_PAT}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    payload = {
        "event_type": "execute_linkedin_actions",
        "client_payload": {"action_id": action_id}
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=8)
        return {"status_code": r.status_code}
    except Exception as e:
        logger.warning(f"Could not dispatch workflow: {e}")
        return {}


def get_redis_client():
    if not UPSTASH_REDIS_REST_URL or not UPSTASH_REDIS_REST_TOKEN:
        raise ValueError("Missing UPSTASH_REDIS_REST_URL or UPSTASH_REDIS_REST_TOKEN environment variable.")
    return Redis(url=UPSTASH_REDIS_REST_URL, token=UPSTASH_REDIS_REST_TOKEN)


def generate_linkedin_content():
    """Generates 1 Daily Post, 1 Quote-repost commentary, 3 Comments, and 3 Connection Notes using Gemini API."""
    if not GEMINI_API_KEY:
        raise ValueError("Missing GEMINI_API_KEY environment variable.")

    prompt = """You are an elite B2B LinkedIn Thought Leader, Senior Web Developer, and Shopify Expert.
Generate a comprehensive daily LinkedIn automation batch consisting of 4 distinct actions:

1. "post": A high-impact, professional thought-leadership post (150-250 words) on cutting-edge topics (e.g., Shopify & Shopify Plus, Custom Liquid Themes, Headless Commerce, Web Performance, React/Next.js, Conversion Rate Optimization). Include a captivating hook, concise bulleted takeaways, an engaging question call-to-action (CTA), and 3-5 relevant hashtags.
2. "quote_repost": A sharp 2-3 sentence commentary (40-75 words) offering an authoritative, forward-looking perspective to pair with a quote-repost of high-value industry content.
3. "comments": A list of exactly 3 distinct, insightful, value-adding comments (30-60 words each) suitable for engaging with peers' posts in cloud computing and tech.
4. "connects": A list of exactly 3 personalized connection request notes (STRICTLY UNDER 280 CHARACTERS each, including spaces) tailored for tech founders, CTOs, and engineering leaders.

CRITICAL: Return ONLY a valid JSON object with no markdown formatting, no code fences (no ```json or ```), and no introductory text.
The JSON must adhere to this exact structure:
{
  "post": "text of post",
  "quote_repost": "text of quote repost commentary",
  "comments": ["comment 1", "comment 2", "comment 3"],
  "connects": ["note 1", "note 2", "note 3"]
}
"""

    models_to_try = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest"]
    raw_text = None
    last_error = None

    for model_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json"
            }
        }
        try:
            logger.info(f"Generating content using Gemini model: {model_name}...")
            resp = requests.post(url, json=payload, timeout=30)
            if resp.status_code == 200:
                result_json = resp.json()
                raw_text = result_json["candidates"][0]["content"]["parts"][0]["text"]
                logger.info(f"Successfully received response from {model_name}.")
                break
            else:
                logger.warning(f"Model {model_name} returned HTTP {resp.status_code}: {resp.text}")
                last_error = f"HTTP {resp.status_code}: {resp.text}"
        except Exception as ex:
            logger.warning(f"Model {model_name} failed with error: {ex}")
            last_error = str(ex)

    if not raw_text:
        raise RuntimeError(f"All Gemini models failed. Last error: {last_error}")

    # Clean markdown fences if any were included
    clean_text = raw_text.strip()
    if clean_text.startswith("```"):
        lines = clean_text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean_text = "\n".join(lines).strip()

    content_data = json.loads(clean_text)

    # Validate structure
    required_keys = ["post", "quote_repost", "comments", "connects"]
    for key in required_keys:
        if key not in content_data:
            raise KeyError(f"Missing required key in generated content: {key}")

    if not isinstance(content_data["comments"], list) or len(content_data["comments"]) < 3:
        raise ValueError("Expected at least 3 comments in content_data['comments']")
    if not isinstance(content_data["connects"], list) or len(content_data["connects"]) < 3:
        raise ValueError("Expected at least 3 connection notes in content_data['connects']")

    return content_data


def build_slack_block_kit(action_id: str, content_data: dict) -> dict:
    """Builds an interactive Slack Block Kit message with all 4 actions and interactive approval buttons."""
    post_preview = content_data["post"]
    if len(post_preview) > 500:
        post_preview = post_preview[:497] + "..."

    quote_preview = content_data["quote_repost"]
    comments_formatted = "\n".join([f"• *#{i+1}:* {c}" for i, c in enumerate(content_data["comments"][:3])])
    connects_formatted = "\n".join([f"• *#{i+1}:* _{n}_ ({len(n)} chars)" for i, n in enumerate(content_data["connects"][:3])])

    return {
        "text": f"LinkedIn Automation Batch {action_id} Pending Approval",
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": "🤖 LinkedIn Daily Automation — Pending Approval",
                    "emoji": True
                }
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"🔑 *Action ID:* `{action_id}` | ⏰ *Created:* <!date^{int(time.time())}^{{date_num}} {{time_secs}}|{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}>"
                    }
                ]
            },
            {"type": "divider"},
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"📝 *1. Daily Thought Leadership Post Draft:*\n```{post_preview}```"
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"🔁 *2. Quote-Repost Commentary:*\n> {quote_preview}"
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"💬 *3. Target Post Comments (3):*\n{comments_formatted}"
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"🤝 *4. Personalized Connection Notes (3):*\n{connects_formatted}"
                }
            },
            {"type": "divider"},
            {
                "type": "actions",
                "block_id": "approval_actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "✅ Approve & Dispatch Runner",
                            "emoji": True
                        },
                        "style": "primary",
                        "value": f"approve_{action_id}",
                        "action_id": "btn_approve"
                    },
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "✏️ Edit in Dashboard",
                            "emoji": True
                        },
                        "url": "https://linkdlen-auto-arwet.vercel.app",
                        "action_id": "btn_edit_dashboard"
                    },
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "🔄 Regenerate",
                            "emoji": True
                        },
                        "value": f"regenerate_{action_id}",
                        "action_id": "btn_regenerate"
                    },
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "❌ Reject & Cancel",
                            "emoji": True
                        },
                        "style": "danger",
                        "value": f"reject_{action_id}",
                        "action_id": "btn_reject"
                    }
                ]
            }
        ]
    }


def handle_cron_execution(headers: dict) -> tuple[int, dict]:
    # Optional Vercel Cron Secret validation
    if CRON_SECRET:
        auth_header = headers.get("Authorization") or headers.get("authorization", "")
        if auth_header != f"Bearer {CRON_SECRET}":
            logger.warning("Unauthorized cron invocation attempt.")
            return 401, {"error": "Unauthorized: invalid or missing CRON_SECRET"}

    redis = get_redis_client()

    # Master Calendar Kill-Switch Check (Global Pause/Stop)
    try:
        master_cal_status = redis.get("linkedin_calendar_master_status") or "ACTIVE"
        if str(master_cal_status).upper() == "PAUSED":
            logger.info("Calendar automation is globally PAUSED by user. Halting cron execution.")
            return 200, {
                "status": "Paused",
                "message": "Calendar execution is currently paused by the user. Automation halted."
            }
    except Exception as e:
        logger.warning(f"Error checking calendar master status: {e}")

    # Check if a 30-day pre-planned schedule exists for today in Redis
    day_num = str(int(time.strftime("%d")))
    content_data = None
    is_auto_pilot = False
    day_title = ""

    raw_cal = redis.get("linkedin_monthly_calendar")
    if raw_cal:
        try:
            cal_dict = json.loads(raw_cal)
            if day_num in cal_dict:
                planned_day = cal_dict[day_num]
                day_title = planned_day.get("theme", planned_day.get("title", f"Day {day_num}"))

                # Check if Day is designated as Rest / Skip Day by user
                if planned_day.get("is_rest_day") or planned_day.get("is_skip_day"):
                    logger.info(f"Day {day_num} is designated as a REST/SKIP DAY in the monthly calendar. Skipping automated execution.")
                    return 200, {
                        "status": "Skipped",
                        "day_num": day_num,
                        "message": f"Day {day_num} is configured as a rest/skip day in the monthly calendar."
                    }

                logger.info(f"Found pre-scheduled content for Day {day_num} ('{day_title}'). Using planned batch!")
                if planned_day.get("post_text"):
                    content_data = {
                        "post": planned_day.get("post_text", ""),
                        "quote_repost": planned_day.get("quote_repost", ""),
                        "comments": planned_day.get("comments", [
                            "Great perspective on this architectural shift.",
                            "What tradeoffs did your team observe during implementation?",
                            "Monitoring and tracing are non-negotiable here."
                        ]),
                        "connects": planned_day.get("connects", [
                            "Hi {first_name}, saw your insights on cloud infrastructure and wanted to connect!"
                        ])
                    }
                else:
                    content_data = planned_day.get("data")

                is_auto_pilot = bool(planned_day.get("is_auto_pilot") or planned_day.get("auto_pilot", False))
        except Exception as e:
            logger.warning(f"Could not load monthly calendar for today: {e}")

    if not content_data:
        logger.info("Generating fresh daily LinkedIn automation content via Gemini...")
        content_data = generate_linkedin_content()

    action_id = f"action_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    record = {
        "action_id": action_id,
        "status": "APPROVED" if is_auto_pilot else "PENDING",
        "created_at": time.time(),
        "created_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "data": content_data,
        "is_auto_pilot": is_auto_pilot,
        "day_num": day_num,
        "day_title": day_title,
        "execution_log": []
    }

    redis.set(action_id, json.dumps(record))
    try:
        redis.lpush("linkedin_actions_history", action_id)
    except Exception as e:
        logger.warning(f"Could not push to linkedin_actions_history: {e}")

    logger.info(f"Stored action {action_id} in Upstash Redis (Status: {record['status']}).")

    if is_auto_pilot:
        logger.info(f"Auto-pilot enabled for Day {day_num}. Dispatched GitHub Actions cloud runner!")
        trigger_github_workflow(action_id)

    if not SLACK_WEBHOOK_URL:
        raise ValueError("Missing SLACK_WEBHOOK_URL environment variable.")

    slack_payload = build_slack_block_kit(action_id, content_data)
    slack_resp = requests.post(SLACK_WEBHOOK_URL, json=slack_payload, timeout=10)
    slack_resp.raise_for_status()

    logger.info(f"Sent approval notification to Slack for action {action_id}.")

    return 200, {
        "status": "Success",
        "action_id": action_id,
        "message": "Content generated, stored in Redis, and dispatched to Slack for approval."
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            status_code, body = handle_cron_execution(self.headers)
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode("utf-8"))
        except Exception as e:
            logger.exception("Error executing cron job:")
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

    def do_POST(self):
        self.do_GET()
