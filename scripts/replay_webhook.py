import hashlib
import hmac
import os
import sys
import uuid

import httpx
from dotenv import load_dotenv

# 1. Load the webhook secret from .env
load_dotenv()
secret = os.environ["GR_GITHUB_WEBHOOK_SECRET"]

# 2. Read the saved payload as raw bytes
fixture_path = sys.argv[1]
with open(fixture_path, "rb") as f:
    body = f.read()

# 3. Sign it exactly the way GitHub does
signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

# 4. Build the same headers GitHub sends
headers = {
    "Content-Type": "application/json",
    "X-GitHub-Event": "pull_request",
    "X-GitHub-Delivery": str(uuid.uuid4()),
    "X-Hub-Signature-256": signature,
}

# 5. Send it to your local server
response = httpx.post("http://localhost:8000/webhooks", content=body, headers=headers)
print(response.status_code, response.text)