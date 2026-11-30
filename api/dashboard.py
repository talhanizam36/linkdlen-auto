import os
import json
import time
import uuid
import base64
import hashlib
import logging
from urllib.parse import urlparse, parse_qs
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
DEFAULT_MASTER_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "Talha@LinkedIn2025!")


def get_master_password(redis: Redis) -> str:
    try:
        saved = redis.get("dashboard_master_password")
        if saved:
            return saved.decode("utf-8") if isinstance(saved, bytes) else str(saved)
    except Exception:
        pass
    return DEFAULT_MASTER_PASSWORD


def get_valid_token(redis: Redis) -> str:
    pw = get_master_password(redis)
    return hashlib.sha256(f"{pw}:autolink-salt-2026".encode("utf-8")).hexdigest()


def is_authorized(handler_instance: BaseHTTPRequestHandler, redis: Redis) -> bool:
    expected = get_valid_token(redis)
    
    # 1. Check Authorization header
    auth_header = handler_instance.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header.split("Bearer ", 1)[1].strip()
        if token == expected:
            return True

    # 2. Check query parameter ?token=
    try:
        parsed = urlparse(handler_instance.path)
        qs = parse_qs(parsed.query)
        if "token" in qs and qs["token"][0].strip() == expected:
            return True
    except Exception:
        pass

    return False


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


def trigger_github_workflow(action_id: str, dry_run: bool = False, fast_mode: bool = False) -> dict:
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
        "client_payload": {
            "action_id": action_id,
            "dry_run": "true" if dry_run else "false",
            "fast_mode": "true" if fast_mode else "false"
        }
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=10)
    if resp.status_code != 204:
        raise RuntimeError(f"GitHub dispatch failed with HTTP {resp.status_code}: {resp.text}")
    return {"status": "dispatched", "action_id": action_id}


def generate_fresh_batch(custom_topic: str = "") -> dict:
    if not GEMINI_API_KEY:
        raise ValueError("Missing GEMINI_API_KEY environment variable.")

    topic_clause = f"\nCRITICAL SPECIAL FOCUS: The user specifically requested this post topic/theme: '{custom_topic}'. Tailor all post hooks, bullet takeaways, and commentary around this theme.\n" if custom_topic else ""

    prompt = f"""You are an elite B2B LinkedIn Thought Leader, Senior Web Developer, and Shopify Expert.
Generate a comprehensive daily LinkedIn automation batch consisting of 4 distinct actions:
{topic_clause}
1. "post": A high-impact, professional thought-leadership post (150-250 words) on cutting-edge topics (e.g., Shopify & Shopify Plus, Custom Liquid Themes, Headless Commerce, Web Performance, React/Next.js, Conversion Rate Optimization). Include a captivating hook, concise bulleted takeaways, an engaging question call-to-action (CTA), and 3-5 relevant hashtags (e.g., #Shopify #WebDevelopment #Ecommerce #ShopifyPlus).
2. "quote_repost": A sharp 2-3 sentence commentary (40-75 words) offering an authoritative, forward-looking perspective to pair with a quote-repost of high-value industry content.
3. "comments": A list of exactly 3 distinct, insightful, value-adding comments (30-60 words each) suitable for engaging with peers' posts in cloud computing and tech.
4. "connects": A list of exactly 3 personalized connection request notes (STRICTLY UNDER 280 CHARACTERS each, including spaces) tailored for tech founders, CTOs, and engineering leaders.

CRITICAL: Return ONLY a valid JSON object with no markdown formatting, no code fences (no ```json or ```), and no introductory text.
The JSON must adhere to this exact structure:
{{
  "post": "text of post",
  "quote_repost": "text of quote repost commentary",
  "comments": ["comment 1", "comment 2", "comment 3"],
  "connects": ["note 1", "note 2", "note 3"]
}}
"""

    models_to_try = ["gemini-2.5-flash", "gemini-flash-latest", "gemini-3.5-flash-lite"]
    raw_text = None
    last_error = None

    for model_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"}
        }
        try:
            resp = requests.post(url, json=payload, timeout=15)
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


def generate_30_day_calendar(topic_focus: str = "") -> dict:
    if not GEMINI_API_KEY:
        raise ValueError("Missing GEMINI_API_KEY environment variable.")

    current_month_label = time.strftime("%B %Y", time.gmtime())
    prompt = f"""You are an elite B2B LinkedIn Thought Leader, Senior Web Developer, and Shopify Expert.
Generate a comprehensive 30-Day LinkedIn Content Calendar roadmap specifically tailored for {current_month_label}.
{f"Special Domain Focus: '{topic_focus}'" if topic_focus else "Special Domain Focus: Shopify & Shopify Plus, Custom Liquid Themes, Headless Commerce, Web Performance, React/Next.js, and E-Commerce Growth."}

For each day (Day 1 to Day 30), provide:
- "day": integer (1 to 30)
- "theme": One of ["Architecture Monday", "Case Study Tuesday", "Tech Breakdown Wednesday", "Founder Lesson Thursday", "Future AI Friday", "Weekend Wisdom Saturday", "Strategy Sunday"]
- "title": Short catchy hook / post topic (under 12 words)
- "post": Engaging thought leadership post draft (100-180 words) with hook, 3 bullet points, CTA question, and 3-4 hashtags.
- "quote_repost": 2-sentence commentary for an industry quote-repost.
- "comments": 2 insightful comments for peer posts.
- "connects": 2 personalized connection invite notes under 250 characters.

Return ONLY a valid JSON object with a single key "days" containing the array of 30 day objects.
{{
  "days": [
    {{
      "day": 1,
      "theme": "Architecture Monday",
      "title": "Decoupling Microservices with EventBridge",
      "post": "Most companies adopt serverless for cost savings, but stay for architectural velocity...",
      "quote_repost": "Event-driven architecture is no longer optional in modern cloud engineering.",
      "comments": ["Fascinating breakdown of asynchronous decoupled patterns!", "Total agreement on tracing."],
      "connects": ["Hi! Loved your recent insights on distributed cloud systems.", "Hi! Great work in tech engineering."]
    }}
  ]
}}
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
            resp = requests.post(url, json=payload, timeout=60)
            if resp.status_code == 200:
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                break
            else:
                last_error = f"HTTP {resp.status_code}: {resp.text}"
        except Exception as ex:
            last_error = str(ex)

    if not raw_text:
        raise RuntimeError(f"Gemini 30-day calendar generation failed: {last_error}")

    clean = raw_text.strip()
    if clean.startswith("```"):
        lines = clean.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean = "\n".join(lines).strip()

    data = json.loads(clean)
    days = data.get("days", [])
    
    cal_dict = {}
    for d in days:
        day_num = d.get("day", 1)
        cal_dict[str(day_num)] = {
            "day": day_num,
            "theme": d.get("theme", "Thought Leadership"),
            "title": d.get("title", f"Day {day_num} Topic"),
            "status": "SCHEDULED",
            "auto_pilot": True,
            "time": "08:30 AM UTC",
            "data": {
                "post": d.get("post", ""),
                "quote_repost": d.get("quote_repost", ""),
                "comments": d.get("comments", ["Insightful take!", "Great perspective."]),
                "connects": d.get("connects", ["Hi, loved your recent post on cloud!", "Hi, great work in tech."])
            }
        }
    return cal_dict


def generate_viral_hooks(topic: str = "") -> dict:
    if not GEMINI_API_KEY:
        return {
            "contrarian": f"Most engineering teams think '{topic or 'tech scaling'}' is an infrastructure problem. In reality, it is an architectural discipline problem.",
            "data": f"We audited over 40 cloud architectures this quarter. 68% of compute spend was idle provisioned capacity.",
            "story": f"3 years ago, a silent deadlock brought our core pipeline to a complete halt at 2 AM. Here is what it taught me about decoupling."
        }

    prompt = f"""Generate 3 distinct, high-converting LinkedIn post opening hooks for the topic: '{topic or "Cloud Architecture & Tech Leadership"}'.
Requirements:
1. 'contrarian': A bold pattern-interrupt hook that challenges common consensus. (1-2 punchy lines)
2. 'data': A data/metrics-driven hook quoting a surprising percentage or cost metric. (1-2 punchy lines)
3. 'story': A narrative story or personal engineering lesson hook. (1-2 punchy lines)

Output strictly a JSON object:
{{
  "contrarian": "...",
  "data": "...",
  "story": "..."
}}
"""
    models_to_try = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest"]
    raw_text = None
    last_error = None

    for model_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 300}
        }
        try:
            resp = requests.post(url, json=payload, timeout=15)
            if resp.status_code == 200:
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                break
            else:
                last_error = f"HTTP {resp.status_code}: {resp.text}"
        except Exception as ex:
            last_error = str(ex)

    fallback = {
        "contrarian": f"Most engineering teams think '{topic or 'tech scaling'}' is an infrastructure problem. In reality, it is an architectural discipline problem.",
        "data": f"We audited over 40 cloud architectures this quarter. 68% of compute spend was idle provisioned capacity.",
        "story": f"3 years ago, a silent deadlock brought our core pipeline to a complete halt at 2 AM. Here is what it taught me about decoupling."
    }

    if not raw_text:
        return fallback

    clean = raw_text.strip()
    if clean.startswith("```"):
        lines = clean.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean = "\n".join(lines).strip()
    try:
        return json.loads(clean)
    except Exception:
        return fallback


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

            # Security Guard: Require Authentication
            if not is_authorized(self, redis):
                self.send_response(401)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "error": "Unauthorized. Master password required.",
                    "auth_required": True
                }).encode("utf-8"))
                return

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

            raw_custom_kw = redis.get("linkedin_custom_keywords")
            custom_keywords = raw_custom_kw.decode("utf-8") if isinstance(raw_custom_kw, bytes) else (raw_custom_kw or "")

            raw_sched = redis.get("linkedin_schedule_preference")
            schedule_pref = json.loads(raw_sched) if raw_sched else {
                "time": "08:00 AM UTC",
                "cron": "0 8 * * *",
                "human_review_required": True
            }

            raw_profile = redis.get("linkedin_profile_info")
            profile_info = json.loads(raw_profile) if raw_profile else {
                "name": "Talha Nizam",
                "headline": "Cloud Architect | Tech Founder & Lead",
                "profile_url": "https://www.linkedin.com/in/talha-nizam",
                "status": "Active (Encrypted in GitHub Secrets)" if is_linkedin_connected() else "Not Linked",
                "avatar_initials": "TN"
            }

            raw_cal = redis.get("linkedin_monthly_calendar")
            monthly_calendar = json.loads(raw_cal) if raw_cal else {}

            raw_crm = redis.get("linkedin_prospect_crm")
            crm_leads = json.loads(raw_crm) if raw_crm else []

            raw_cal_status = redis.get("linkedin_calendar_master_status") or "ACTIVE"

            data = {
                "calendar_status": raw_cal_status,
                "crm": crm_leads,
                "status": "online",
                "current_batch": current_batch,
                "history": history_items,
                "profile": profile_info,
                "calendar": monthly_calendar,
                "settings": {
                    "stealth": stealth_settings,
                    "persona": selected_persona,
                    "custom_keywords": custom_keywords,
                    "schedule_preference": schedule_pref
                },
                "integrations": {
                    "gemini": bool(GEMINI_API_KEY),
                    "redis": bool(UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN),
                    "slack": bool(SLACK_WEBHOOK_URL),
                    "github": bool(GH_PAT and GH_REPO),
                    "linkedin_connected": is_linkedin_connected(),
                    "linkedin_session_status": (redis.get("linkedin_session_status") or "active"),
                    "repo": GH_REPO
                },
                "schedule": {
                    "cron": schedule_pref.get("cron", "0 8 * * *"),
                    "description": f"Daily at {schedule_pref.get('time', '08:00 AM UTC')}",
                    "next_run_hint": f"Every morning at {schedule_pref.get('time', '08:00 AM UTC')}"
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

            # 1. Login Authentication Endpoint (Publicly accessible with password)
            if action_type == "login":
                provided_pw = body.get("password", "").strip()
                master_pw = get_master_password(redis)
                if provided_pw and provided_pw == master_pw:
                    token = get_valid_token(redis)
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "success": True,
                        "token": token,
                        "message": "Welcome back Talha! Dashboard unlocked."
                    }).encode("utf-8"))
                    return
                else:
                    self.send_response(401)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "success": False,
                        "error": "Incorrect master password. Access denied."
                    }).encode("utf-8"))
                    return

            # Security Guard: All other endpoints require valid Bearer token
            if not is_authorized(self, redis):
                self.send_response(401)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "error": "Unauthorized. Please enter dashboard password.",
                    "auth_required": True
                }).encode("utf-8"))
                return

            # Change Master Password
            if action_type == "change_password":
                old_pw = body.get("old_password", "").strip()
                new_pw = body.get("new_password", "").strip()
                master_pw = get_master_password(redis)
                if old_pw != master_pw:
                    self.send_response(400)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Current password incorrect."}).encode("utf-8"))
                    return
                if len(new_pw) < 6:
                    self.send_response(400)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "New password must be at least 6 characters."}).encode("utf-8"))
                    return
                redis.set("dashboard_master_password", new_pw)
                new_token = hashlib.sha256(f"{new_pw}:autolink-salt-2026".encode("utf-8")).hexdigest()
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "token": new_token,
                    "message": "Master password successfully updated!"
                }).encode("utf-8"))
                return

            # Save Custom Lead Keywords & Advanced Targeting
            if action_type == "save_custom_keywords":
                raw_kw = body.get("keywords")
                if isinstance(raw_kw, (dict, list)):
                    kw_str = json.dumps(raw_kw)
                else:
                    kw_str = str(raw_kw or "").strip()
                redis.set("linkedin_custom_keywords", kw_str)
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Custom lead targeting saved to Redis!",
                    "custom_keywords": kw_str
                }).encode("utf-8"))
                return

            # Generate 30-Day Monthly Content Calendar
            if action_type == "generate_monthly_calendar":
                topic_focus = body.get("topic_focus", "").strip()
                logger.info(f"Generating 30-day monthly calendar (Focus: '{topic_focus}')...")
                cal_data = generate_30_day_calendar(topic_focus=topic_focus)
                redis.set("linkedin_monthly_calendar", json.dumps(cal_data))
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Full 30-Day Content Calendar successfully generated by Gemini AI!",
                    "calendar": cal_data
                }).encode("utf-8"))
                return

            # Save specific day in calendar
            if action_type == "save_calendar_day":
                day_num = str(body.get("day"))
                day_data = body.get("day_data", {})
                raw_cal = redis.get("linkedin_monthly_calendar")
                cal_dict = json.loads(raw_cal) if raw_cal else {}
                cal_dict[day_num] = day_data
                redis.set("linkedin_monthly_calendar", json.dumps(cal_dict))
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": f"Day {day_num} successfully updated in monthly calendar!",
                    "day_data": day_data
                }).encode("utf-8"))
                return

            # Generate 3-Variation Viral Opening Hooks (Lean < 100 tokens)
            if action_type == "generate_viral_hooks":
                topic_query = body.get("topic", "").strip()
                hooks_data = generate_viral_hooks(topic=topic_query)
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "hooks": hooks_data
                }).encode("utf-8"))
                return

            # Smart Lead CRM - Save / Log contacted prospect
            if action_type == "save_crm_prospect":
                prospect = body.get("prospect", {})
                raw_crm = redis.get("linkedin_prospect_crm")
                crm_list = json.loads(raw_crm) if raw_crm else []
                # Check duplicate by name or profile_url
                target_url = prospect.get("profile_url", "").strip().lower()
                target_name = prospect.get("name", "").strip().lower()
                exists = any(
                    (target_url and l.get("profile_url", "").strip().lower() == target_url) or
                    (target_name and l.get("name", "").strip().lower() == target_name)
                    for l in crm_list
                )
                if not exists and (target_name or target_url):
                    crm_list.insert(0, prospect)
                    redis.set("linkedin_prospect_crm", json.dumps(crm_list))
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Prospect logged to CRM" if not exists else "Prospect already in CRM",
                    "crm": crm_list
                }).encode("utf-8"))
                return

            # Smart Lead CRM - Clear or Reset list
            if action_type == "clear_crm_prospects":
                redis.set("linkedin_prospect_crm", json.dumps([]))
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Lead CRM history cleared",
                    "crm": []
                }).encode("utf-8"))
                return

            # Save LinkedIn Profile Info
            if action_type == "save_profile_info":
                profile_payload = body.get("profile", {})
                redis.set("linkedin_profile_info", json.dumps(profile_payload))
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "LinkedIn profile metadata updated!",
                    "profile": profile_payload
                }).encode("utf-8"))
                return

            # Master Calendar Kill-Switch (ACTIVE vs PAUSED)
            if action_type == "set_calendar_status":
                new_status = body.get("status", "PAUSED").upper()
                if new_status not in ["ACTIVE", "PAUSED"]:
                    new_status = "PAUSED"
                redis.set("linkedin_calendar_master_status", new_status)
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "status": new_status,
                    "message": f"Calendar automation is now {new_status}!"
                }).encode("utf-8"))
                return

            # Save Automation Schedule Preference
            if action_type == "save_schedule_preference":
                pref = body.get("schedule", {})
                redis.set("linkedin_schedule_preference", json.dumps(pref))
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Schedule preference saved!",
                    "schedule": pref
                }).encode("utf-8"))
                return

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
                redis.set("linkedin_session_status", "active")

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
                custom_topic = body.get("topic", "").strip()
                logger.info(f"Dashboard requested fresh Gemini generation (Topic: '{custom_topic or 'Default'}' )...")
                content_data = generate_fresh_batch(custom_topic=custom_topic)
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
                if "target_post_url" in body:
                    record["target_post_url"] = body["target_post_url"].strip()
                if "dry_run" in body:
                    record["dry_run"] = bool(body["dry_run"])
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
                if "target_post_url" in body:
                    record["target_post_url"] = body["target_post_url"].strip()
                dry_run_flag = bool(body.get("dry_run", False))
                fast_mode_flag = bool(body.get("fast_mode", False))
                record["dry_run"] = dry_run_flag
                record["fast_mode"] = fast_mode_flag
                redis.set(action_id, json.dumps(record))
                trigger_github_workflow(action_id, dry_run=dry_run_flag, fast_mode=fast_mode_flag)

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
