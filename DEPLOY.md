# Deploying grizzly-review to Azure (Option C)

The intake (webhook receiver) runs in Azure. The reviewer runs on your laptop and
**pulls** jobs from a queue. Nothing in Azure, and nothing on the internet, can
open a connection to your laptop. There are no tunnels.

```
GitHub ──webhook──▶ Azure Container App (intake) ──▶ Service Bus queue
                                                            ▲
                         your laptop (worker + Ollama) ─────┘  pulls, outbound only
                         your laptop ──▶ GitHub API (post the review)
```

Run every command from the repo folder unless a step says otherwise. Paste one
block at a time. Lines in these blocks have no `#` comments, because zsh doesn't
treat them as comments.

---

## What it costs

Everything here comes out of the **$200 free credit**, not your card. The free
account can't charge your card unless you upgrade it to pay-as-you-go, so **don't upgrade**.

Rough cost while it's running is about **$10–15 per month of credit**. Most of
that is the always-on intake container and the container registry. Service Bus
costs a fraction of a cent.

The **$1 budget alert** will email you early (at 50¢). That's expected. It
proves the alarm works; it isn't a charge to your card.

The credit lasts 30 days from signup. After the demo, run
`terraform destroy` (step 10) and everything is gone.

---

## Step 0: Check your tools (once)

In `pyproject.toml`, add these two lines inside `dependencies = [ ... ]`
(the Docker image and the worker both need them):

```
    "azure-identity",
    "azure-servicebus",
```

```bash
az account show --query "{name:name, id:id}" -o table
terraform -version
```

If `az account show` fails, run `az login` first.

Register the Azure services this uses. This is free and only takes a minute or two:

```bash
for ns in Microsoft.App Microsoft.ContainerRegistry Microsoft.ServiceBus Microsoft.KeyVault Microsoft.OperationalInsights Microsoft.Consumption; do az provider register --namespace $ns; done
```

## Step 1: Fill in your settings

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
az account show --query id -o tsv
```

Open `terraform.tfvars` in Cursor. Paste the ID that printed as `subscription_id`
and put your email in `alert_email`. This file is gitignored.

## Step 2: Create the infrastructure (everything except the container)

```bash
terraform init
terraform validate
terraform plan -out tfplan
```

Read the plan. It should **add** about 20 resources and **change or destroy nothing**.
Look for the resource group, registry, Key Vault, Service Bus namespace and queue,
two identities, role assignments and the budget. There is no container app yet,
because there's no image to run.

```bash
terraform apply tfplan
```

It takes about 3–5 minutes, and part of that is deliberate waiting for Azure
permissions to take effect.

## Step 3: Put the webhook secret in Key Vault

This copies the secret from your `.env` straight into Key Vault, so you never
paste it into the terminal and it never appears in Terraform state or Git.

```bash
az keyvault secret set --vault-name "$(terraform output -raw key_vault_name)" --name github-webhook-secret --value "$(grep '^GR_GITHUB_WEBHOOK_SECRET=' ../../.env | cut -d= -f2-)" --output none
```

No output means it worked.

## Step 4: Build the intake image

Commit your changes first, because the image is tagged with the commit ID. Keep using **the same terminal window** through step 5, since `$TAG` lives only in that window.

**Option A: build in Azure (no Docker needed).**

```bash
TAG=$(git rev-parse --short HEAD)
az acr build --registry "$(terraform output -raw acr_name)" --image grizzly-review-intake:$TAG ../..
```

If that fails with **`TasksOperationsNotAllowed`**, Azure is blocking build tasks on
free-credit accounts. Use option B.

**Option B: build on the Mac with Docker Desktop** (the personal plan is free).
`--platform linux/amd64` matters on Apple Silicon, because Azure runs Intel/AMD.

```bash
TAG=$(git rev-parse --short HEAD)
ACR=$(terraform output -raw acr_login_server)
az acr login --name "$(terraform output -raw acr_name)"
docker buildx build --platform linux/amd64 -t $ACR/grizzly-review-intake:$TAG --push ../..
```

The `.dockerignore` keeps `.env`, `*.pem`, `data/` and `.venv` out of the image.
To check, look at the build output's context size: it should be small (well under 1 MB).

## Step 5: Create the intake container

```bash
terraform plan -var intake_image_tag=$TAG -out tfplan
terraform apply tfplan
terraform output webhook_url
```

Check that it's alive:

```bash
curl -s "$(terraform output -raw webhook_url | sed 's#/webhooks#/health#')"
```

You should see `{"status":"ok"}`. If you don't, wait a minute and try again. The
first start pulls the image.

Then send a fake webhook to prove it rejects unsigned requests:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST "$(terraform output -raw webhook_url)" -d '{}'
```

You should get **401**.

## Step 6: Point the GitHub App at Azure

GitHub → your **sandbox org** → Settings → Developer settings → GitHub Apps →
**rizzly-review-dev-joshua** → Edit.

- **Webhook URL:** paste the `webhook_url` output
- **Webhook secret:** leave it as is (it's the same secret you put in Key Vault)
- **Active:** checked
- Save

## Step 7: Connect the laptop worker

From the **repo folder** (`cd ../..`), install the Azure libraries:

```bash
cd ../..
uv pip install -e ".[dev]"
```

Then add the queue settings and the worker's receive-only credential to `.env`.
The credential comes straight from Terraform into the gitignored `.env`, without
showing on screen:

```bash
cd infra/terraform
{
  echo ""
  echo "GR_QUEUE_BACKEND=servicebus"
  echo "GR_SERVICEBUS_FQDN=$(terraform output -raw servicebus_fqdn)"
  echo "GR_SERVICEBUS_QUEUE=$(terraform output -raw servicebus_queue)"
  echo "AZURE_TENANT_ID=$(terraform output -raw worker_tenant_id)"
  echo "AZURE_CLIENT_ID=$(terraform output -raw worker_client_id)"
  echo "AZURE_CLIENT_SECRET=$(terraform output -raw worker_client_secret)"
} >> ../../.env
cd ../..
```

That credential can **only receive messages from this one queue**. It can't read
Key Vault, change Azure, or see anything else. The worker refuses to start
without it, so it never falls back to your own (much more powerful) `az login`.

Make sure Ollama is running, then start the worker:

```bash
ollama list
python -m grizzly_review.worker
```

You should see `WORKER: pulling from sb-....servicebus.windows.net/review-jobs`.

## Step 8: Run a real end-to-end test

In the sandbox org's `test-repo`, push a new commit to an open PR (or open a new one).

**In the worker terminal**, you should see the same flow as your local replay:
FETCHED → REDACTED → USAGE → REVIEWED → POSTED, then `SETTLED: completed`.

**On GitHub**, check two things:

- The review appears on the PR.
- The GitHub App's **Advanced → Recent Deliveries** shows the delivery with a **202** response.

**Worker off test:** stop the worker (Ctrl+C), push another commit, wait a minute,
then start it again. It picks up the waiting job. The queue held it while the
laptop was off.

## Step 9: Watch the logs (optional)

```bash
cd infra/terraform
az containerapp logs show --name "$(az containerapp list -g "$(terraform output -raw resource_group)" --query "[0].name" -o tsv)" --resource-group "$(terraform output -raw resource_group)" --follow
```

## Step 10: Tear it all down

```bash
cd infra/terraform
terraform destroy
```

Then remove the `GR_QUEUE_BACKEND` line from `.env` (or set it to `memory`) to go
back to fully local mode, and set the GitHub App's webhook back to the placeholder URL.

---

## If something goes wrong

| Symptom | Likely cause | Fix |
|---|---|---|
| Recent Deliveries shows **401** | The Key Vault secret doesn't match GitHub's | Re-run step 3, then restart the app: `az containerapp revision restart` (or re-run step 5) |
| Recent Deliveries shows **500** and the logs mention Service Bus "Unauthorized" | Role assignment not active yet | Wait 5 minutes and redeliver from Recent Deliveries |
| Worker: `Unauthorized` / `401` from Service Bus | Wrong `AZURE_*` values in `.env` | Check there's only one copy of each line in `.env` |
| Worker sits idle and Recent Deliveries shows 200 "skipped" | The filter skipped it (draft PR, bot author, or not owner/member/collaborator) | That's working as designed; the reason is in the response body |
| `terraform apply` fails on the Key Vault secret with 403 | Your Key Vault role hadn't propagated yet | Run `terraform apply` again |
| A job lands in the dead-letter queue | The ticket was invalid, or it failed 5 times | In the Azure portal: Service Bus → queue → Service Bus Explorer → Dead-letter tab |

## Security notes

- **Inbound to the laptop: nothing.** The worker only makes outbound HTTPS
  connections, to Service Bus and to GitHub. Ollama stays on `localhost:11434`.
- **Job tickets are IDs only** (repo, PR number, commit SHA). The worker fetches
  the title, description and diff from GitHub itself. So a message put on the queue
  can't smuggle in a prompt. Anything with extra fields is dead-lettered, and a
  ticket for an old commit is skipped.
- **No keys or connection strings:** Service Bus has local (SAS) auth turned off.
  The intake uses a managed identity; the worker uses a receive-only service principal.
- **Terraform state contains the worker's client secret.** It stays in
  `infra/terraform/terraform.tfstate` on your laptop and is gitignored. Rotating
  the secret is `terraform apply -replace=azuread_application_password.worker`,
  then redo step 7.
- **Intake is capped at one replica**, so a flood of junk requests can't scale up cost.
