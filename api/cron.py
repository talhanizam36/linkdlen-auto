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

# Initialize Gemini Client
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
UPSTASH_REDIS_REST_URL = os.environ.get("UPSTASH_REDIS_REST_URL")
UPSTASH_REDIS_REST_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")
CRON_SECRET = os.environ.get("CRON_SECRET")


def get_redis_client():
    if not UPSTASH_REDIS_REST_URL or not UPSTASH_REDIS_REST_TOKEN:
        raise ValueError("Missing UPSTASH_REDIS_REST_URL or UPSTASH_REDIS_REST_TOKEN environment variable.")
    return Redis(url=UPSTASH_REDIS_REST_URL, token=UPSTASH_REDIS_REST_TOKEN)


def generate_linkedin_content():
    """Generates 1 Daily Post, 1 Quote-repost commentary, 3 Comments, and 3 Connection Notes using Gemini API."""
    if not GEMINI_API_KEY:
        raise ValueError("Missing GEMINI_API_KEY environment variable.")

    # Try modern google-genai first, fall back to google-generativeai
    prompt = """You are an elite B2B LinkedIn Thought Leader, Tech Founder, and Cloud Architect.
Generate a comprehensive daily LinkedIn automation batch consisting of 4 distinct actions:

1. "post": A high-impact, professional thought-leadership post (150-250 words) on cutting-edge topics (e.g., Cloud Architecture, Serverless Systems, AI Engineering, DevOps). Include a captivating hook, concise bulleted takeaways, an engaging question call-to-action (CTA), and 3-5 relevant hashtags.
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

    raw_text = ""
    # List of models in order of priority (gemini-flash-latest confirmed active on this key)
    models_to_try = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-1.5-pro"]
    
    for model_name in models_to_try:
        try:
            from google import genai
            client = genai.Client(api_key=GEMINI_API_KEY)
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
            )
            raw_text = response.text
            if raw_text:
                logger.info(f"Successfully generated content using model: {model_name}")
                break
        except Exception as e:
            logger.info(f"Failed with google.genai {model_name} ({e}), trying legacy SDK fallback...")
            try:
                import google.generativeai as legacy_genai
                legacy_genai.configure(api_key=GEMINI_API_KEY)
                model = legacy_genai.GenerativeModel(model_name)
                response = model.generate_content(prompt)
                raw_text = response.text
                if raw_text:
                    logger.info(f"Successfully generated content with legacy SDK: {model_name}")
                    break
            except Exception as legacy_err:
                logger.warning(f"Model {model_name} failed on legacy SDK: {legacy_err}")
                continue

    if not raw_text:
        raise RuntimeError("Failed to generate content from any Gemini model.")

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
    """Core logic to generate content, store in Upstash Redis, and send Slack notification."""
    # Optional Vercel Cron Secret validation
    if CRON_SECRET:
        auth_header = headers.get("Authorization") or headers.get("authorization", "")
        expected_auth = f"Bearer {CRON_SECRET}"
        if auth_header != expected_auth:
            logger.warning("Unauthorized cron invocation attempt.")
            return 401, {"error": "Unauthorized: invalid or missing CRON_SECRET"}

    # Step 1: Generate AI Content
    logger.info("Generating daily LinkedIn automation content via Gemini...")
    content_data = generate_linkedin_content()

    # Step 2: Save to Upstash Redis
    action_id = f"action_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    record = {
        "action_id": action_id,
        "status": "PENDING",
        "created_at": time.time(),
        "created_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "data": content_data,
        "execution_log": []
    }

    redis = get_redis_client()
    redis.set(action_id, json.dumps(record))
    try:
        redis.lpush("linkedin_actions_history", action_id)
    except Exception as e:
        logger.warning(f"Could not push to linkedin_actions_history: {e}")

    logger.info(f"Stored action {action_id} in Upstash Redis with status PENDING.")

    # Step 3: Send Slack Interactive Message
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
        # Support POST for manual testing
        self.do_GET()
