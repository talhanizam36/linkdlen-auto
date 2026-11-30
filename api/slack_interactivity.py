import os
import json
import time
import hmac
import hashlib
import logging
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs
import requests
from upstash_redis import Redis

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

UPSTASH_REDIS_REST_URL = os.environ.get("UPSTASH_REDIS_REST_URL")
UPSTASH_REDIS_REST_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
GH_PAT = os.environ.get("GH_PAT")
GH_REPO = os.environ.get("GH_REPO", "talhanizam36/linkdlen-auto")
SLACK_SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET")


def get_redis_client():
    if not UPSTASH_REDIS_REST_URL or not UPSTASH_REDIS_REST_TOKEN:
        raise ValueError("Missing UPSTASH_REDIS_REST_URL or UPSTASH_REDIS_REST_TOKEN.")
    return Redis(url=UPSTASH_REDIS_REST_URL, token=UPSTASH_REDIS_REST_TOKEN)


def verify_slack_signature(headers: dict, raw_body: str) -> bool:
    """Verifies that the incoming request originated from Slack using HMAC SHA256."""
    if not SLACK_SIGNING_SECRET:
        logger.error("SLACK_SIGNING_SECRET is not set; rejecting request.")
        return False

    timestamp = headers.get("X-Slack-Request-Timestamp") or headers.get("x-slack-request-timestamp")
    signature = headers.get("X-Slack-Signature") or headers.get("x-slack-signature")

    if not timestamp or not signature:
        logger.error("Missing Slack timestamp or signature header.")
        return False

    # Prevent replay attacks older than 5 minutes
    if abs(time.time() - int(timestamp)) > 60 * 5:
        logger.error("Slack request timestamp is outside the 5-minute tolerance window.")
        return False

    sig_basestring = f"v0:{timestamp}:{raw_body}".encode("utf-8")
    computed_signature = (
        "v0="
        + hmac.new(
            SLACK_SIGNING_SECRET.encode("utf-8"),
            sig_basestring,
            hashlib.sha256
        ).hexdigest()
    )

    return hmac.compare_digest(computed_signature, signature)


def update_slack_message(response_url: str, message_text: str, status_badge: str, action_id: str, user_name: str):
    """Updates the interactive Slack message in-place to disable buttons and display final outcome."""
    if not response_url:
        return

    updated_payload = {
        "replace_original": True,
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": "🤖 LinkedIn Daily Automation Status",
                    "emoji": True
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Action ID:* `{action_id}`\n*Status:* {status_badge}\n*Decided by:* @{user_name}\n*Details:* {message_text}"
                }
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"Updated at <!date^{int(time.time())}^{{date_num}} {{time_secs}}|{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}>"
                    }
                ]
            }
        ]
    }

    try:
        requests.post(response_url, json=updated_payload, timeout=5)
    except Exception as e:
        logger.error(f"Failed to update Slack message via response_url: {e}")


def trigger_github_workflow(action_id: str) -> dict:
    """Triggers GitHub Actions workflow via repository_dispatch event."""
    if not GH_PAT:
        raise ValueError("Missing GH_PAT environment variable for triggering GitHub Actions.")
    if not GH_REPO:
        raise ValueError("Missing GH_REPO environment variable (format: owner/repo).")

    url = f"https://api.github.com/repos/{GH_REPO}/dispatches"
    headers = {
        "Authorization": f"Bearer {GH_PAT}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    payload = {
        "event_type": "execute_linkedin_actions",
        "client_payload": {
            "action_id": action_id
        }
    }

    logger.info(f"Dispatching GitHub Actions workflow on {GH_REPO} for action {action_id}...")
    resp = requests.post(url, json=payload, headers=headers, timeout=10)

    if resp.status_code != 204:
        error_msg = f"GitHub dispatch failed with HTTP {resp.status_code}: {resp.text}"
        logger.error(error_msg)
        raise RuntimeError(error_msg)

    logger.info(f"Successfully dispatched GitHub Actions workflow for action {action_id}.")
    return {"status": "dispatched", "repo": GH_REPO, "action_id": action_id}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
            raw_body = self.rfile.read(content_length).decode("utf-8")

            # Verify Slack Signature
            if not verify_slack_signature(self.headers, raw_body):
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid Slack request signature"}).encode("utf-8"))
                return

            parsed_form = parse_qs(raw_body)
            payload_str = parsed_form.get("payload", ["{}"])[0]
            payload = json.loads(payload_str)

            actions = payload.get("actions", [])
            if not actions:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "No actions found in payload"}).encode("utf-8"))
                return

            action_raw_value = actions[0].get("value", "")
            user_info = payload.get("user", {})
            user_name = user_info.get("name") or user_info.get("username") or user_info.get("id", "slack_user")
            response_url = payload.get("response_url")

            redis = get_redis_client()

            # Handle Regenerate Batch
            if action_raw_value.startswith("regenerate_"):
                from api.cron import generate_linkedin_content, build_slack_block_kit
                new_content = generate_linkedin_content()
                new_action_id = f"action_{int(time.time())}_{action_raw_value[-6:]}"
                new_record = {
                    "action_id": new_action_id,
                    "status": "PENDING",
                    "created_at": time.time(),
                    "data": new_content
                }
                redis.set(new_action_id, json.dumps(new_record))
                redis.set("latest_action_id", new_action_id)
                slack_webhook = os.environ.get("SLACK_WEBHOOK_URL")
                if slack_webhook:
                    requests.post(slack_webhook, json=build_slack_block_kit(new_action_id, new_content), timeout=8)
                update_slack_message(
                    response_url=response_url,
                    message_text=f"Regenerated fresh batch `{new_action_id}` and posted a new approval card below.",
                    status_badge="🔄 *REGENERATED*",
                    action_id=action_raw_value.replace("regenerate_", ""),
                    user_name=user_name
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "REGENERATED", "new_action_id": new_action_id}).encode("utf-8"))
                return

            # Handle Rejection
            if action_raw_value.startswith("reject_"):
                action_id = action_raw_value.replace("reject_", "")
                record_raw = redis.get(action_id)
                record = json.loads(record_raw) if record_raw else {"action_id": action_id}

                record["status"] = "REJECTED"
                record["rejected_by"] = user_name
                record["rejected_at"] = time.time()
                redis.set(action_id, json.dumps(record))

                logger.info(f"Action {action_id} REJECTED by @{user_name}.")
                update_slack_message(
                    response_url=response_url,
                    message_text="Automation batch was rejected. No actions will be executed.",
                    status_badge="❌ *REJECTED*",
                    action_id=action_id,
                    user_name=user_name
                )

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "REJECTED", "action_id": action_id}).encode("utf-8"))
                return

            # Handle Approval
            action_id = action_raw_value.replace("approve_", "")
            record_raw = redis.get(action_id)
            if not record_raw:
                err_msg = f"Action ID {action_id} not found in Upstash Redis."
                logger.error(err_msg)
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": err_msg}).encode("utf-8"))
                return

            record = json.loads(record_raw)

            # Idempotency check: avoid re-triggering if already approved or executed
            if record.get("status") in ["APPROVED", "EXECUTING", "EXECUTED"]:
                msg = f"Action {action_id} was already {record.get('status')}."
                logger.warning(msg)
                update_slack_message(
                    response_url=response_url,
                    message_text=f"This action is already {record.get('status')}. Ignoring duplicate approval.",
                    status_badge=f"ℹ️ *{record.get('status')}*",
                    action_id=action_id,
                    user_name=user_name
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": record.get("status"), "action_id": action_id}).encode("utf-8"))
                return

            record["status"] = "APPROVED"
            record["approved_by"] = user_name
            record["approved_at"] = time.time()
            redis.set(action_id, json.dumps(record))

            # Trigger GitHub Actions runner
            try:
                trigger_github_workflow(action_id)
                update_slack_message(
                    response_url=response_url,
                    message_text="Approved! GitHub Actions Playwright runner has been dispatched to execute the LinkedIn actions.",
                    status_badge="🚀 *APPROVED & DISPATCHED*",
                    action_id=action_id,
                    user_name=user_name
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "APPROVED",
                    "action_id": action_id,
                    "dispatched": True
                }).encode("utf-8"))
            except Exception as gh_err:
                record["dispatch_error"] = str(gh_err)
                redis.set(action_id, json.dumps(record))
                update_slack_message(
                    response_url=response_url,
                    message_text=f"Approved in Redis, but failed to dispatch GitHub Actions: {gh_err}",
                    status_badge="⚠️ *DISPATCH_FAILED*",
                    action_id=action_id,
                    user_name=user_name
                )
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "APPROVED_BUT_DISPATCH_FAILED",
                    "error": str(gh_err)
                }).encode("utf-8"))

        except Exception as e:
            logger.exception("Error processing Slack interactivity webhook:")
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

    def do_GET(self):
        # Health check endpoint
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"status": "healthy", "service": "slack_interactivity"}).encode("utf-8"))
