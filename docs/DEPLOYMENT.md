# Deployment: a single AWS server

This runbook deploys the whole application to one Amazon EC2 instance with Docker Compose (ADR-021). It suits a pilot or a small organization: about $30–40 a month, with nothing to operate beyond one machine. Section 11 lists what it doesn't cover and when to move on.

```text
Internet ── 80/443 ──> Caddy (TLS from Let's Encrypt, web UI, /api proxy)
                          │
                          └──> api (uvicorn, 2 processes) ──┐
                               worker (extraction, export,  ├──> Postgres 16
                                       notifications) ──────┘
                                  │            │
                     S3 receipts bucket   Claude API, QuickBooks / ERPNext
EBS volume (encrypted): Postgres data, QuickBooks token, certificates
S3 (encrypted): receipts bucket (versioned, ADR-022), backup bucket (nightly dumps)
```

Files: `Dockerfile` (images `app` and `proxy`), `docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/production.env.example`, `deploy/backup.sh`, `deploy/restore.sh`.

What the stack does:
- **Caddy** is the only container with open ports. It gets and renews the certificate for `DOMAIN`, redirects http to https, serves the built UI and forwards `/api/*` to the API, so the UI and the API share one origin (no CORS, ADR-018). It sets HSTS, a Content-Security-Policy and other security headers, caps request bodies at 12 MB, and writes an access log without query-string codes, cookies or other headers.
- **migrate** runs `alembic upgrade head` and exits. The API and the worker start only after it succeeds, so every update applies its migrations first.
- **api** and **worker** run the same image as a non-root user. The worker gets `SIGTERM` and two minutes to finish its current job on shutdown. The API doesn't receive `ANTHROPIC_API_KEY`.
- **Postgres** is reachable only inside the compose network. The database, the rotated QuickBooks token and the certificates live in named Docker volumes on the instance's disk.
- **Receipts** go to a private S3 bucket (ADR-022), written once and never overwritten. The API and the worker reach it with the instance role's temporary credentials; no access keys are stored anywhere.

## 1. AWS resources

Create these in one region (the one closest to your users):

| Resource | Setting |
|---|---|
| EC2 instance | `t4g.medium` (2 vCPU ARM, 4 GB), Ubuntu Server 24.04 LTS (arm64). `t4g.small` works for a few users if you add 2 GB of swap for builds. |
| Root volume | 30 GB gp3, **encrypted** (receipts and reimbursement details are on it). |
| Elastic IP | Attached to the instance, so the address survives stop/start. |
| Security group | Inbound 80 and 443 (TCP) and 443 (UDP, HTTP/3) from anywhere. SSH (22) only from your own IP, or none if you use Session Manager. |
| Instance metadata | IMDSv2 required, **hop limit 2** (Actions → Instance settings → Modify instance metadata options). With the default of 1, containers can't get the instance role's credentials. |
| Receipts bucket | e.g. `acme-expense-receipts`. Block all public access, default encryption (SSE-S3, or SSE-KMS with `S3_SERVER_SIDE_ENCRYPTION=aws:kms` and `S3_KMS_KEY_ID`), **versioning on**, a lifecycle rule that expires *noncurrent* versions after 90 days. No rule for current objects: receipts are evidence. |
| Backup bucket | Separate from the receipts. Block all public access, default encryption, versioning, a lifecycle rule that expires objects after 30–90 days. |
| IAM role (instance profile) | `AmazonSSMManagedInstanceCore` (Session Manager) plus the policy below. |
| EBS snapshots | Data Lifecycle Manager policy: daily snapshot of the root volume, keep 7. |
| Status-check alarm | CloudWatch alarm on `StatusCheckFailed_System` with the **recover** action. |
| Budget | AWS Budgets alert at your monthly limit. |

Instance role policy (replace the bucket names; `S3_PREFIX`, if set, narrows the receipts resource):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "Receipts", "Effect": "Allow",
     "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
     "Resource": "arn:aws:s3:::acme-expense-receipts/*"},
    {"Sid": "ReceiptsReadiness", "Effect": "Allow",
     "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::acme-expense-receipts"},
    {"Sid": "Backups", "Effect": "Allow",
     "Action": "s3:PutObject", "Resource": "arn:aws:s3:::acme-expense-backups/*"}
  ]
}
```

`DeleteObject` is only used to remove a receipt whose upload failed to commit; with versioning on, even that leaves a recoverable version. `ListBucket` lets `/ready` check the bucket (`HeadBucket`). The role can't delete object versions, change the bucket or read the backups.

A nonprofit can apply for AWS credits through TechSoup; they cover this setup many times over.

## 2. DNS

Point a host name (for example `expenses.example.org`) at the Elastic IP with an `A` record. Caddy can only get a certificate once the name resolves to the server and ports 80 and 443 are reachable.

## 3. Prepare the server

Connect with Session Manager or SSH, then:

```bash
sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get -y install git unattended-upgrades
curl -fsSL https://get.docker.com | sudo sh        # Docker Engine + Compose plugin
sudo usermod -aG docker ubuntu                     # log out and back in afterwards
sudo snap install aws-cli --classic                # for uploading backups to S3
```

`unattended-upgrades` installs Ubuntu security updates automatically. Update Docker images by redeploying (section 9).

## 4. Configure

```bash
sudo mkdir -p /opt/ai-expense-agent && sudo chown ubuntu: /opt/ai-expense-agent
git clone https://github.com/nccas-us/ai-expense-agent.git /opt/ai-expense-agent
cd /opt/ai-expense-agent
cp deploy/production.env.example .env && chmod 600 .env
openssl rand -hex 32          # paste as POSTGRES_PASSWORD
nano .env
```

Fill in at least `DOMAIN`, `ACME_EMAIL`, `POSTGRES_PASSWORD`, `AWS_REGION`, `S3_BUCKET` and `ANTHROPIC_API_KEY`. The application refuses to start in production with development tokens, the mock AI provider, the mock export adapter, an http `PUBLIC_BASE_URL` or insecure cookies, so a wrong setting shows up in `docker compose logs` instead of running quietly.

The repository is private, so the clone needs credentials: a read-only deploy key or a fine-grained token limited to this repository.

## 5. Start

```bash
docker compose -f docker-compose.prod.yml up -d --build --wait
curl https://expenses.example.org/api/v1/ready      # {"status":"ready","checks":{"database":"ok","storage":"ok"}}
```

The first build takes a few minutes. `--wait` returns once Postgres, the API and Caddy are healthy. The worker has no health check; `docker compose -f docker-compose.prod.yml logs worker` should show `Worker started (provider: anthropic, ...)`.

## 6. First admin and sign-in

```bash
docker compose -f docker-compose.prod.yml exec api \
  python -m app.cli bootstrap-admin --org-name "Your Org" --email you@example.org --name "Your Name"
```

It prints a one-time invitation link (7 days). Open it, set a password or continue with Google, then invite everyone else from **Users**. Then set up categories, a policy and approvers in the UI.

For Google sign-in, add `https://<DOMAIN>/api/v1/auth/oidc/google/callback` as an authorized redirect URI on the OAuth client (README, "Sign in with Google"), put `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env`, publish the OAuth consent screen (or list test users), and restart: `docker compose -f docker-compose.prod.yml up -d`.

## 7. Backups

`deploy/backup.sh` writes a database dump (`pg_dump` custom format) and an archive of the QuickBooks token to `/var/backups/ai-expense-agent` (owner-only), uploads both to `BACKUP_S3_URI` with server-side encryption when it's set, and deletes local copies older than `BACKUP_KEEP_DAYS`. Run it nightly from root's crontab (`sudo crontab -e`):

```cron
15 3 * * * cd /opt/ai-expense-agent && bash deploy/backup.sh >> /var/log/ai-expense-backup.log 2>&1
```

Receipts aren't in these backups: they are in the receipts bucket, where versioning keeps every object recoverable (a delete or an overwrite only adds a version). For protection against losing the bucket or the account, add S3 Replication to a bucket in another region.

Dumps contain reimbursement details and the data read from receipts. Keep the backup bucket private, and limit who can read it as strictly as who can sign in as finance. The daily EBS snapshots are a second, independent copy of the server's disk.

## 8. Restore

```bash
cd /opt/ai-expense-agent
bash deploy/restore.sh /var/backups/ai-expense-agent/expense-<stamp>.dump \
                       /var/backups/ai-expense-agent/files-<stamp>.tar.gz
```

It asks you to type `restore`, stops the proxy, API and worker, recreates the database from the dump, replaces the QuickBooks token, then starts everything (migrations bring an older backup up to the current schema). Download from S3 first if the server's copies are gone (`aws s3 cp s3://.../expense-<stamp>.dump .`). On a new server, do sections 3–5 first, then restore.

Test a restore before the pilot starts, and after major changes: SECURITY.md §10 requires it.

## 9. Updates

```bash
cd /opt/ai-expense-agent
bash deploy/backup.sh                                          # migrations only go forward
git pull
docker compose -f docker-compose.prod.yml up -d --build --wait
docker image prune -f
```

Expect a few seconds without service while the containers restart. To roll back, check out the previous commit and redeploy; if that release's migrations changed the schema, restore the backup taken before the update as well.

## 10. Operating it

```bash
docker compose -f docker-compose.prod.yml ps                  # status and health
docker compose -f docker-compose.prod.yml logs -f api worker  # application logs (IDs and codes, no receipt contents)
docker compose -f docker-compose.prod.yml logs proxy          # access log (JSON)
docker compose -f docker-compose.prod.yml restart worker
df -h /                                                        # disk: receipts and backups grow
```

Container logs rotate at 5 × 10 MB per service. Add an external uptime check on `https://<DOMAIN>/api/v1/ready` (Route 53 health check, or any uptime service) that alerts you; nothing in the stack alerts on its own.

To try the stack locally, set `DOMAIN=localhost` (Caddy then uses its own local certificate authority, so the browser warns) and use a production-style `.env` in a separate checkout: production refuses the development `.env`.

## 11. Limits and when to move on

- **One machine, one availability zone.** An instance or zone failure means downtime until the instance recovers or is rebuilt from a snapshot or backup. Updates cause a short outage. If that's not acceptable, move Postgres to RDS (Multi-AZ, point-in-time recovery) and the API and worker to ECS Fargate behind a load balancer; receipts are already in S3, so nothing else has to move.
- **Restoring an old dump doesn't remove newer receipts** from the bucket; they stay there, unreferenced. A receipt deleted from the bucket is recovered by restoring its previous version in S3.
- **No per-IP rate limiting.** Stock Caddy has none; password sign-in is protected by the per-account lockout (ADR-020). Add a rate-limit module, or AWS WAF in front of a load balancer, before a public pilot.
- **No malware scanning of uploads**, no email channel (invitations and resets are links admins hand over), no MFA beyond what Google enforces (ROADMAP Phase 8).
- **Secrets live in `.env`** on the server (mode 600, never in git or the images). Moving them to SSM Parameter Store or Secrets Manager is the next step when more people administer the server.
- **The images are built on the server** from the checked-out commit. Python dependencies resolve within the ranges in `pyproject.toml` at build time; the web dependencies are locked (`package-lock.json`).
