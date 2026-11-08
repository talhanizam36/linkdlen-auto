import os
import json
import time
import uuid
import base64
import logging
from http.server import BaseHTTPRequestHandler
import requests
from upstash_redis import Redis

try:
    from nacl import encoding, public
except ImportError:
    public = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
UPSTASH_REDIS_REST_URL = os.environ.get("UPSTASH_REDIS_REST_URL")
UPSTASH_REDIS_REST_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")
GH_PAT = os.environ.get("GH_PAT")
GH_REPO = os.environ.get("GH_REPO", "talhanizam36/linkdlen-auto")


def get_redis_client():
    if not UPSTASH_REDIS_REST_URL or not UPSTASH_REDIS_REST_TOKEN:
        raise ValueError("Missing UPSTASH_REDIS_REST_URL or UPSTASH_REDIS_REST_TOKEN.")
    return Redis(url=UPSTASH_REDIS_REST_URL, token=UPSTASH_REDIS_REST_TOKEN)


def is_linkedin_connected() -> bool:
    if not GH_PAT or not GH_REPO:
        return False
    try:
        url = f"https://api.github.com/repos/{GH_REPO}/actions/secrets"
        headers = {"Authorization": f"Bearer {GH_PAT}", "Accept": "application/vnd.github+json"}
        r = requests.get(url, headers=headers, timeout=6)
        if r.status_code == 200:
            names = [s.get("name") for s in r.json().get("secrets", [])]
            return "LINKEDIN_LI_AT_COOKIE" in names
    except Exception as e:
        logger.warning(f"Could not check GitHub secrets: {e}")
    return False


def save_github_secret(secret_name: str, secret_value: str) -> bool:
    if not GH_PAT or not GH_REPO:
        raise ValueError("Missing GH_PAT or GH_REPO for GitHub secret update.")
    if not public:
        raise RuntimeError("PyNaCl library not available for secret encryption.")

    headers = {"Authorization": f"Bearer {GH_PAT}", "Accept": "application/vnd.github+json"}

    # Get public key
    pk_url = f"https://api.github.com/repos/{GH_REPO}/actions/secrets/public-key"
    r = requests.get(pk_url, headers=headers, timeout=8)
    if r.status_code != 200:
        raise RuntimeError(f"Failed to fetch GitHub public key: {r.status_code} - {r.text}")

    pk_data = r.json()
    key_id = pk_data["key_id"]
    public_key_b64 = pk_data["key"]

    # Encrypt
    pk = public.PublicKey(public_key_b64.encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(pk)
    encrypted = sealed_box.encrypt(secret_value.strip().encode("utf-8"))
    encrypted_b64 = base64.b64encode(encrypted).decode("utf-8")

    # Put secret
    put_url = f"https://api.github.com/repos/{GH_REPO}/actions/secrets/{secret_name}"
    put_resp = requests.put(put_url, headers=headers, json={"encrypted_value": encrypted_b64, "key_id": key_id}, timeout=8)

    if put_resp.status_code not in [201, 204]:
        raise RuntimeError(f"Failed to set GitHub secret {secret_name}: {put_resp.status_code} - {put_resp.text}")

    return True


def trigger_github_workflow(action_id: str) -> dict:
    if not GH_PAT or not GH_REPO:
        raise ValueError("Missing GH_PAT or GH_REPO for GitHub Actions dispatch.")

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
    resp = requests.post(url, json=payload, headers=headers, timeout=10)
    if resp.status_code != 204:
        raise RuntimeError(f"GitHub dispatch failed with HTTP {resp.status_code}: {resp.text}")
    return {"status": "dispatched", "action_id": action_id}


def generate_fresh_batch() -> dict:
    if not GEMINI_API_KEY:
        raise ValueError("Missing GEMINI_API_KEY environment variable.")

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

    models_to_try = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest"]
    raw_text = None
    last_error = None

    for model_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"}
        }
        try:
            resp = requests.post(url, json=payload, timeout=25)
            if resp.status_code == 200:
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                break
            else:
                last_error = f"HTTP {resp.status_code}: {resp.text}"
        except Exception as ex:
            last_error = str(ex)

    if not raw_text:
        raise RuntimeError(f"Gemini generation failed: {last_error}")

    clean = raw_text.strip()
    if clean.startswith("```"):
        lines = clean.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean = "\n".join(lines).strip()

    return json.loads(clean)


class handler(BaseHTTPRequestHandler):
    def _send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors()
        self.end_headers()

    def do_GET(self):
        try:
            redis = get_redis_client()
            history_ids = redis.lrange("linkedin_actions_history", 0, 15) or []

            history_items = []
            current_batch = None

            for aid in history_ids:
                raw = redis.get(aid)
                if raw:
                    item = json.loads(raw)
                    history_items.append({
                        "action_id": item.get("action_id"),
                        "status": item.get("status"),
                        "created_iso": item.get("created_iso"),
                        "approved_by": item.get("approved_by"),
                        "post_preview": item.get("data", {}).get("post", "")[:120] + "..." if item.get("data", {}).get("post") else "",
                    })
                    if item.get("status") in ["PENDING", "APPROVED"] and not current_batch:
                        current_batch = item

            if not current_batch and history_ids:
                latest_raw = redis.get(history_ids[0])
                if latest_raw:
                    current_batch = json.loads(latest_raw)

            # Retrieve saved stealth settings & active persona
            raw_stealth = redis.get("linkedin_stealth_settings")
            stealth_settings = json.loads(raw_stealth) if raw_stealth else {
                "typing_jitter": 35,
                "cooldown_mins": 10,
                "comment_strategy": "dynamic"
            }

            raw_persona = redis.get("linkedin_selected_persona")
            selected_persona = raw_persona.decode("utf-8") if isinstance(raw_persona, bytes) else (raw_persona or "Cloud Founders")

            data = {
                "status": "online",
                "current_batch": current_batch,
                "history": history_items,
                "settings": {
                    "stealth": stealth_settings,
                    "persona": selected_persona
                },
                "integrations": {
                    "gemini": bool(GEMINI_API_KEY),
                    "redis": bool(UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN),
                    "slack": bool(SLACK_WEBHOOK_URL),
                    "github": bool(GH_PAT and GH_REPO),
                    "linkedin_connected": is_linkedin_connected(),
                    "repo": GH_REPO
                },
                "schedule": {
                    "cron": "0 8 * * *",
                    "description": "Daily at 08:00 AM UTC",
                    "next_run_hint": "Every morning at 08:00 AM UTC"
                }
            }

            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))

        except Exception as e:
            logger.exception("Dashboard GET error:")
            self.send_response(500)
            self._send_cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

    def do_POST(self):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
            raw_body = self.rfile.read(content_length).decode("utf-8")
            body = json.loads(raw_body) if raw_body else {}

            action_type = body.get("action")
            action_id = body.get("action_id")
            redis = get_redis_client()

            # Save Stealth & Anti-Bot settings
            if action_type == "save_stealth_settings":
                stealth_settings = body.get("stealth_settings", {})
                redis.set("linkedin_stealth_settings", json.dumps(stealth_settings))
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Stealth Shield settings successfully saved!",
                    "stealth_settings": stealth_settings
                }).encode("utf-8"))
                return

            # Save Active Lead Persona
            if action_type == "save_persona":
                persona = body.get("persona", "Cloud Founders").strip()
                redis.set("linkedin_selected_persona", persona)
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": f"Active persona set to '{persona}'",
                    "persona": persona
                }).encode("utf-8"))
                return

            # Test LinkedIn Session Cookie Format
            if action_type == "test_linkedin_cookie":
                cookie_val = body.get("cookie_value", "").strip()
                is_valid_format = len(cookie_val) > 40 and (cookie_val.startswith("AQED") or cookie_val.startswith("AQEE") or "AQ" in cookie_val[:6])
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "valid_format": is_valid_format,
                    "length": len(cookie_val),
                    "message": "Valid LinkedIn li_at cookie format!" if is_valid_format else "Invalid cookie format. Standard li_at starts with 'AQED...' and has ~140-200 characters."
                }).encode("utf-8"))
                return

            # Handle direct LinkedIn Cookie Linking from Dashboard!
            if action_type == "save_linkedin_cookie":
                cookie_val = body.get("cookie_value", "").strip()
                if not cookie_val:
                    self.send_response(400)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "cookie_value cannot be empty"}).encode("utf-8"))
                    return

                logger.info("Dashboard requested saving LINKEDIN_LI_AT_COOKIE to GitHub Secrets...")
                save_github_secret("LINKEDIN_LI_AT_COOKIE", cookie_val)

                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "LinkedIn Session Cookie successfully saved & linked to GitHub Actions Secrets!"
                }).encode("utf-8"))
                return

            if action_type == "generate_new":
                logger.info("Dashboard requested fresh Gemini content generation...")
                content_data = generate_fresh_batch()
                new_id = f"action_{int(time.time())}_{uuid.uuid4().hex[:6]}"
                record = {
                    "action_id": new_id,
                    "status": "PENDING",
                    "created_at": time.time(),
                    "created_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "data": content_data,
                    "execution_log": []
                }
                redis.set(new_id, json.dumps(record))
                redis.lpush("linkedin_actions_history", new_id)

                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "action_id": new_id, "batch": record}).encode("utf-8"))
                return

            if not action_id:
                self.send_response(400)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "action_id is required"}).encode("utf-8"))
                return

            raw_item = redis.get(action_id)
            if not raw_item:
                self.send_response(404)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": f"Batch {action_id} not found"}).encode("utf-8"))
                return

            record = json.loads(raw_item)

            if action_type == "save_draft":
                updated_data = body.get("data", {})
                record["data"]["post"] = updated_data.get("post", record["data"].get("post", ""))
                record["data"]["quote_repost"] = updated_data.get("quote_repost", record["data"].get("quote_repost", ""))
                record["data"]["comments"] = updated_data.get("comments", record["data"].get("comments", []))
                record["data"]["connects"] = updated_data.get("connects", record["data"].get("connects", []))
                if "enabled_actions" in body:
                    record["enabled_actions"] = body["enabled_actions"]
                record["edited_at"] = time.time()
                redis.set(action_id, json.dumps(record))

                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": "Draft changes saved to Redis", "batch": record}).encode("utf-8"))
                return

            elif action_type == "approve":
                record["status"] = "APPROVED"
                record["approved_by"] = "Dashboard User"
                record["approved_at"] = time.time()
                if "enabled_actions" in body:
                    record["enabled_actions"] = body["enabled_actions"]
                redis.set(action_id, json.dumps(record))
                trigger_github_workflow(action_id)

                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": "Approved and GitHub Actions dispatched!", "batch": record}).encode("utf-8"))
                return

            elif action_type == "reject":
                record["status"] = "REJECTED"
                record["rejected_by"] = "Dashboard User"
                record["rejected_at"] = time.time()
                redis.set(action_id, json.dumps(record))

                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": "Batch rejected", "batch": record}).encode("utf-8"))
                return

            else:
                self.send_response(400)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": f"Unknown action: {action_type}"}).encode("utf-8"))

        except Exception as e:
            logger.exception("Dashboard POST error:")
            self.send_response(500)
            self._send_cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
