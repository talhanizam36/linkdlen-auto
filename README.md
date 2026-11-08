# Serverless LinkedIn Automation Agent

A fully automated, human-in-the-loop LinkedIn growth engine built on **Vercel Serverless**, **Google Gemini AI**, **Upstash Redis**, **Slack Interactive Approvals**, and **GitHub Actions Playwright Runner**.

---

## 🏗 Architecture Overview

```mermaid
flowchart TD
    A[Vercel Cron: Daily 8:00 AM UTC] -->|Triggers /api/cron| B[Gemini AI Engine]
    B -->|Generates Post, Quote-Repost, 3 Comments, 3 Invites| C[Upstash Redis: State PENDING]
    C -->|Sends Interactive Block Kit Message| D[Slack Approval Channel]
    D -->|Human clicks 'Approve & Publish'| E[Vercel Webhook: /api/slack_interactivity]
    E -->|Updates Redis to APPROVED| C
    E -->|Dispatches repository_dispatch| F[GitHub Actions Workflow]
    F -->|Spins up Ubuntu + Playwright Chromium| G[scripts/linkedin_executor.py]
    G -->|Authenticates via li_at cookie| H[LinkedIn Execution]
    H -->|1. Publishes Post| H
    H -->|2. Quote-Reposts Content| H
    H -->|3. Submits 3 Comments| H
    H -->|4. Sends 3 Personalized Invites| H
    H -->|Updates Redis to EXECUTED & Notifies Slack| I[Execution Complete 🎉]
```

---

## 📁 Repository Structure

```
.
├── vercel.json                         # Vercel Deployment & Daily Cron Configuration
├── requirements.txt                    # Project Python Dependencies
├── .env.example                        # Reference environment variables
├── api/
│   ├── cron.py                         # Vercel Cron Handler & Gemini AI Content Generator
│   └── slack_interactivity.py          # Slack Interactive Webhook Receiver & GitHub Dispatcher
├── scripts/
│   └── linkedin_executor.py            # Playwright Automation Engine running on GitHub Actions
└── .github/
    └── workflows/
        └── linkedin_runner.yml         # GitHub Actions Workflow Trigger
```

---

## ⚙️ Environment Variables & Secrets Guide

### 1. Vercel Project Environment Variables
Add these in your **Vercel Dashboard** under **Project Settings → Environment Variables**:

| Variable | Description | Where to find |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | Google Gemini API Key | [Google AI Studio](https://aistudio.google.com/) |
| `UPSTASH_REDIS_REST_URL` | Upstash Redis REST API URL | [Upstash Console](https://console.upstash.com/) |
| `UPSTASH_REDIS_REST_TOKEN` | Upstash Redis REST API Token | [Upstash Console](https://console.upstash.com/) |
| `SLACK_WEBHOOK_URL` | Slack Incoming Webhook URL | Slack App → Incoming Webhooks |
| `SLACK_SIGNING_SECRET` | Slack Application Signing Secret | Slack App → Basic Information → App Credentials |
| `GH_PAT` | GitHub Personal Access Token (`repo` / `workflow` scope) | GitHub → Settings → Developer Settings → PATs |
| `GH_REPO` | Target GitHub repository (`owner/repo`) | E.g., `talhanizam36/linkdlen-auto` |
| `CRON_SECRET` | *(Optional)* Secret token to authorize Vercel Cron | Custom random string |

---

### 2. GitHub Repository Secrets
Add these in your **GitHub Repository** under **Settings → Secrets and variables → Actions**:

| Secret Name | Description |
| :--- | :--- |
| `UPSTASH_REDIS_REST_URL` | Same Upstash Redis REST API URL as Vercel |
| `UPSTASH_REDIS_REST_TOKEN` | Same Upstash Redis REST API Token as Vercel |
| `SLACK_WEBHOOK_URL` | Slack Incoming Webhook for execution status logs |
| `LINKEDIN_LI_AT_COOKIE` | LinkedIn session cookie value (see extraction steps below) |

---

## 🍪 How to Extract Your LinkedIn `li_at` Cookie Safely

1. Log into your target LinkedIn account in a browser (e.g. Google Chrome).
2. Press `F12` (or Right-click → **Inspect**) to open Developer Tools.
3. Switch to the **Application** tab (on Firefox: **Storage**).
4. Under **Storage**, expand **Cookies** and click `https://www.linkedin.com`.
5. Locate the row with Name `li_at`.
6. Copy its **Value** (a string beginning with `AQED...`).
7. Paste this value into your GitHub Repository Secret `LINKEDIN_LI_AT_COOKIE`.

> [!WARNING]
> Do not explicitly log out of your browser session using the "Sign Out" button, as that invalidates the session cookie. Simply close the browser tab.

---

## 💬 Slack App Configuration

1. Visit [api.slack.com/apps](https://api.slack.com/apps) and click **Create New App** → **From scratch**.
2. **Incoming Webhooks:**
   - Enable Incoming Webhooks.
   - Click **Add New Webhook to Workspace** and select your designated channel (e.g., `#linkedin-automation`).
   - Copy the generated Webhook URL and set it as `SLACK_WEBHOOK_URL`.
3. **Interactivity & Shortcuts:**
   - Under Features, click **Interactivity & Shortcuts**.
   - Toggle **Interactivity** to **ON**.
   - Set the **Request URL** to your deployed Vercel endpoint:
     ```
     https://<your-vercel-domain>.vercel.app/api/slack_interactivity
     ```
   - Click **Save Changes**.
4. **Signing Secret:**
   - Go to **Basic Information** → **App Credentials**.
   - Copy **Signing Secret** and save it in Vercel as `SLACK_SIGNING_SECRET`.

---

## 🚀 Deployment Instructions

### Deploy to Vercel

1. Push this repository to GitHub:
   ```bash
   git add .
   git commit -m "feat: complete LinkedIn automation agent codebase"
   git branch -M main
   git push -u origin main
   ```
2. Import the repository in [Vercel](https://vercel.com/new).
3. Configure the environment variables in Vercel.
4. Deploy! Vercel will automatically provision the cron job according to `vercel.json` (daily at 08:00 UTC).

---

## 🧪 Testing & Verification

### 1. Test Content Generation & Slack Message Manually
Trigger the cron endpoint directly in your browser or with cURL:
```bash
curl -X GET https://<your-vercel-domain>.vercel.app/api/cron
```
A rich Slack Block Kit message with interactive buttons will immediately arrive in your Slack channel.

### 2. Test Slack Interaction
- Click **✅ Approve & Publish** in Slack.
- The Slack message will update in-place to show `🚀 APPROVED & DISPATCHED`.
- Check your GitHub repository's **Actions** tab to watch the runner execute in real-time.

### 3. Dry-Run Mode via GitHub Actions
To test Playwright interaction on GitHub Actions without actually clicking the final "Publish" or "Send invitation" buttons:
1. Navigate to **Actions** → **LinkedIn Automation Runner**.
2. Click **Run workflow**.
3. Select `dry_run: true` and `fast_mode: true`.
4. Run workflow and review the step-by-step logs.
