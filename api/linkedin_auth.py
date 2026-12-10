import os
import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urlencode
import requests
from upstash_redis import Redis

LINKEDIN_CLIENT_ID = os.environ.get("LINKEDIN_CLIENT_ID", "")
LINKEDIN_CLIENT_SECRET = os.environ.get("LINKEDIN_CLIENT_SECRET", "")
REDIRECT_URI = os.environ.get(
    "LINKEDIN_REDIRECT_URI",
    "https://linkdlen-auto-arwet.vercel.app/api/linkedin_auth"
)
DASHBOARD_URL = os.environ.get(
    "DASHBOARD_URL",
    "https://linkdlen-auto-arwet.vercel.app"
)


def get_redis():
    url = os.environ.get("UPSTASH_REDIS_REST_URL")
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN")
    if not url or not token:
        return None
    return Redis(url=url, token=token)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if params.get("action") == ["login"]:
            if not LINKEDIN_CLIENT_ID:
                self.send_response(400)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"Missing LINKEDIN_CLIENT_ID environment variable in Vercel.")
                return

            auth_params = urlencode({
                "response_type": "code",
                "client_id": LINKEDIN_CLIENT_ID,
                "redirect_uri": REDIRECT_URI,
                "scope": "openid profile email w_member_social",
            })
            self.send_response(302)
            self.send_header("Location", f"https://www.linkedin.com/oauth/v2/authorization?{auth_params}")
            self.end_headers()
            return

        if "error" in params:
            err_desc = params.get("error_description", ["OAuth failed"])[0]
            self.send_response(302)
            self.send_header("Location", f"{DASHBOARD_URL}/?linkedin_auth=error&msg={err_desc}")
            self.end_headers()
            return

        code = params.get("code", [None])[0]
        if not code:
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": "Missing authorization code"}).encode())
            return

        token_resp = requests.post(
            "https://www.linkedin.com/oauth/v2/accessToken",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": LINKEDIN_CLIENT_ID,
                "client_secret": LINKEDIN_CLIENT_SECRET,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=15,
        )
        if token_resp.status_code != 200:
            self.send_response(302)
            self.send_header("Location", f"{DASHBOARD_URL}/?linkedin_auth=error&msg=Token+exchange+failed")
            self.end_headers()
            return

        access_token = token_resp.json().get("access_token", "")
        userinfo_resp = requests.get(
            "https://api.linkedin.com/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
        userinfo = userinfo_resp.json() if userinfo_resp.status_code == 200 else {}
        sub = userinfo.get("sub", "")
        name = userinfo.get("name", "LinkedIn User")
        email = userinfo.get("email", "")

        redis = get_redis()
        if redis and access_token:
            redis.set("linkedin_oauth_token", access_token)
            if sub:
                redis.set("linkedin_person_urn", f"urn:li:person:{sub}")
            redis.set("linkedin_session_status", "active")
            redis.set("linkedin_profile_info", json.dumps({
                "name": name,
                "headline": f"Official API Connected ({email})" if email else "Official API Connected",
            }))

        self.send_response(302)
        self.send_header("Location", f"{DASHBOARD_URL}/?linkedin_auth=success")
        self.end_headers()
