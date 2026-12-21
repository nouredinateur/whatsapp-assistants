# WhatsApp assistants: PIOLET orders and doctor prescriptions

One FastAPI service with two WhatsApp webhooks:

- **Exercise 1** (`/ex1/webhook`): an order assistant for PIOLET. It reads text or voice notes, sends quotes, replaces old quotes, and reserves stock when the client confirms.
- **Exercise 2** (`/ex2/webhook`): a doctor's assistant. A patient sends a lab result PDF. The bot sends back the prescription that the doctor authorized for that patient, in the same conversation.

WhatsApp goes through the **Meta WhatsApp Cloud API** (Graph API). The bot replies in French. This README is in English.

## Where to find each deliverable

| Deliverable | Location |
| --- | --- |
| Exercise 1: order assistant | `app/ex1.py` (quotes, stock), `app/nlu.py` (Gemini intent), `app/stt.py` (voice notes) |
| Exercise 2: prescription bot | `app/ex2.py` |
| Exercise 2: settings for the doctor | `config/doctor.yaml` and `data/prescriptions/` |
| Webhooks, signature check, Graph API calls | `app/main.py`, `app/whatsapp.py` |
| Database tables | `app/db.py` |
| Tests (82) | `tests/` |
| Terraform sketch (Google Cloud) | `infra/main.tf` |
| CI/CD pipeline (GitHub Actions) | [CI/CD](#cicd-github-actions) section below |
| Reset the demo data (full stock, no quotes) | `python3 scripts/reset_demo.py` |
| Container image | `Dockerfile` |

## Architecture

```
WhatsApp ──> Meta Cloud API ──POST (signed)──> FastAPI /ex1/webhook or /ex2/webhook
                                                 │  1. check X-Hub-Signature-256, else 403
                                                 │  2. keep messages for this number ID only
                                                 │  3. answer 200 at once
                                                 ▼  4. background task
                    ┌──────────────── ex1 ────────────────┐   ┌──────────────── ex2 ────────────────┐
                    │ voice note -> faster-whisper (fr)   │   │ sender number -> one patient        │
                    │ text -> Gemini: JSON intent only    │   │ PDF -> patient ID in the PDF        │
                    │ code: m² -> plates, prices, stock   │   │ must match -> authorized file       │
                    │ quote N supersedes quote N-1        │   │ send once per (patient, file hash)  │
                    │ confirm = guarded stock UPDATE      │   │ upload PDF to Meta, send as document│
                    └─────────────────────────────────────┘   └─────────────────────────────────────┘
                                  │                                          │
                                  └──── Graph API: reply to the sender ──────┘
Storage: SQLAlchemy. SQLite for the demo and tests, Postgres (Cloud SQL) in production.
```

Design choices:

- **The model reads; the code decides.** Gemini (`gemini-3.5-flash`, temperature 0, JSON schema output) only turns a message into an intent: `quote`, `confirm`, `cancel`, `clarify` or `other`, with product references and quantities. Plate counts, prices, totals, stock and quote state are plain Python and SQL. A wrong price or a wrong stock change cannot come from the model.
- **Ambiguity is a question, not a guess.** "Plaques hydrofuges" can be HYD or MINI. The model must ask, and the product reference can only be a catalogue reference (schema `enum`).
- **A confirmation must name the current quote.** "Je valide le devis 1" after quote 2 is refused, and the bot names quote 2. A plain "oui" gets the exact sentence to send.
- **Stock cannot go below zero.** The confirmation runs `UPDATE products SET stock = stock - n WHERE ref = ? AND stock >= n` for each line, in one transaction. If one line fails, nothing is reserved.
- **Exercise 2 never guesses a recipient.** The reply always goes to the exact sender address. The sender number must match exactly one patient in `config/doctor.yaml`. The patient ID printed in the received PDF (`P01`, `P02`) must be that patient. In every other case, the patient gets no file and the doctor gets an alert.
- **No duplicate sends.** Each WhatsApp message ID (`wamid`) is processed once. Meta retries a webhook until it gets a 200, so this matters. Each prescription goes to a patient once, keyed by the SHA-256 of the file. When the doctor replaces the file, the new version can be sent. If the send fails, the slot is freed for the next attempt.
- **No public link to a prescription.** The PDF is uploaded to Meta (`/media`) and sent by media ID.

### Exercise 1 conversation (from the brief)

| Client | Bot |
| --- | --- |
| Il me faut sept mètres carrés de plaques standard. | Devis 1 • Plaque standard (STD), 3 pièces à 9,20 € chacune (7 m² demandés, 9 m² couverts). Total à payer 27,60 €. Pour commander, écrivez ou dites « Je valide le devis 1 ». … |
| Non, finalement cinq plaques hydrofuges grand format | Devis 2 • Remplace le devis 1. Plaque hydrofuge grand format (HYD), 5 pièces à 14,80 € chacune. Total à payer 74,00 €. Pour commander, écrivez ou dites « Je valide le devis 2 ». Vous pouvez aussi modifier la demande ou répondre « Annuler ». |
| Je valide le devis 2 | Votre commande est confirmée ! Référence CMD-2. … (HYD stock 12 → 7) |

### Exercise 2 settings (no code change)

`config/doctor.yaml` is read again on each message, so a change applies at once:

- `doctor_phone_number_id`: the doctor's WhatsApp number, as its Meta "Phone number ID". Patients write to it, and prescriptions go out from it.
- `alert_whatsapp`: the number that gets alerts (optional). WhatsApp delivers free text only within 24 hours of the last message from that number. Outside that window the alert is logged, and the patient reply is not affected.
- `prescriptions_dir`, and for each patient: `id`, `whatsapp`, `prescription` (PDF file name), `authorized`.

To change a prescription, the doctor puts the PDF in `data/prescriptions/` and edits the file name in the YAML file.

## Run the demo

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), a Meta developer account, a Gemini API key (Google AI Studio), and a tunnel (ngrok or cloudflared).

1. Install the dependencies (with the voice extra for voice notes):
   ```bash
   uv sync --extra voice
   cp .env.example .env   # then fill in the values
   ```
2. On [Meta for Developers](https://developers.facebook.com/apps), create an app with the WhatsApp use case. In *WhatsApp → API Setup*:
   - Copy the access token into `META_ACCESS_TOKEN`. The temporary token expires after 24 hours. For a longer demo, create a system user token in Business settings.
   - Copy the "Phone number ID" of the test number into `PIOLET_PHONE_NUMBER_ID` and into `doctor_phone_number_id` in `config/doctor.yaml`.
   - Add your phone in the "To" list and confirm the code. The test number sends only to numbers in this list (5 at most).
3. In *App settings → Basic*, copy the app secret into `META_APP_SECRET`. Choose any string for `META_VERIFY_TOKEN`.
4. Start a tunnel and the service:
   ```bash
   ngrok http 8000        # or: cloudflared tunnel --url http://localhost:8000
   uv run --extra voice uvicorn app.main:app --port 8000 --env-file .env
   ```
5. In *WhatsApp → Configuration → Webhook*, set the callback URL `https://<tunnel>/ex1/webhook` and the verify token. Then subscribe to the `messages` field. An app has one webhook URL, so set `/ex2/webhook` for the Exercise 2 demo.
   If no message reaches the service, check that your app is subscribed to the WhatsApp Business Account. A test account can be subscribed only to Meta's own webhook viewer:
   ```bash
   curl -X POST "https://graph.facebook.com/v23.0/<WABA_ID>/subscribed_apps" -H "Authorization: Bearer $META_ACCESS_TOKEN"
   ```
6. Exercise 1: from your phone, send the three messages above to the test number, as text or voice notes.
7. Exercise 2: put your own number as `whatsapp` of `P01` in `config/doctor.yaml`. Send `bilan-P01.pdf` (in `tests/fixtures/`): you get `ordonnance-P01.pdf`. Send it again: you get "déjà été envoyée". Send `bilan-P02.pdf`: you get no file, and the alert number gets a message.

Notes:

- The first voice note loads the Whisper model (about 500 MB download for `small`, once).
- `GRAPH_API_VERSION` defaults to `v23.0`. Set the newest version that your app shows.

## Tested commands and proposed steps

Tested on 2026-12-21 (WSL2, Python 3.12.3):

| Command | Result |
| --- | --- |
| `uv run pytest -q` | 82 passed |
| 6 real calls to `gemini-3.5-flash` with the brief's messages (7 m² STD; 5 HYD; "je valide le devis deux"; "5 plaques hydrofuges"; "Annuler"; a delivery question) | correct intent for each; the ambiguous request gets a HYD-or-MINI question. One fix: the model said "nous livrons à Casablanca", so the prompt now forbids claims outside the catalogue |
| `uv run ruff check .` | no issues |
| `terraform init -backend=false && terraform validate` (in `infra/`, Terraform 1.9 in Docker) | valid |
| `terraform fmt -check` | no changes |
| `docker build -t whatsapp-assistants .`, then `docker run` with `PORT=8080` | image builds; `/healthz` answers `{"ok":true}`; `faster_whisper` imports |
| `uv run uvicorn app.main:app --env-file .env`, then a GET with the verify token, and an unsigned POST, on `/ex1/webhook` | the challenge comes back; `403 Forbidden` |

Live WhatsApp tests on 2026-12-21 (Meta test number +1 555 653 2747, a real phone, service behind a cloudflared tunnel):

| Exercise | What was sent | Result |
| --- | --- | --- |
| 1 | Voice note, transcribed as "Il me faut sept mètres carrés de plaques standards." | Devis 1: 3 STD plates, 27,60 € |
| 1 | Voice note, transcribed as "Non. Finalement, 5 plaques hydrophuges, grand format." | Devis 2 replaces devis 1: 5 HYD, 74,00 € (same text as the brief) |
| 1 | Voice note, transcribed as "Je valide le devine 2" (a transcription error) | Gemini still reads a confirmation of quote 2: "Votre commande est confirmée !"; HYD stock 12 → 7 |
| 1 | Voice note "Il me faut cinq plaques hydrofuges" | Transcribed by Whisper; the bot asks HYD or MINI |
| 1 | A 3rd order of 5 HYD with 2 left in stock | "Stock insuffisant … 2 pièces disponibles pour 5 demandées" |
| 2 | `bilan-P01.pdf` from the P01 number | `ordonnance-P01.pdf` received, doctor alert sent |
| 2 | `bilan-P01.pdf` again | "déjà été envoyée"; no second file |
| 2 | `bilan-P02.pdf` from the P01 number | Refused: "ne correspond pas à votre dossier"; doctor alert |
| 2 | The text "Hi" | "Merci d'envoyer votre résultat d'analyse au format PDF." |

Recording of exercise 1 (74 s, voice notes, quote 1, quote 2 that replaces it, confirmation): [`docs/ex1-demo.mp4`](docs/ex1-demo.mp4).

Screenshots of exercise 2 (the patient number is hidden in the doctor alert):

![Prescription sent, then the duplicate is blocked](docs/ex2/1-prescription-sent-then-duplicate-blocked.png)
![Wrong patient refused, then a message that is not a PDF](docs/ex2/2-wrong-patient-refused-and-not-a-pdf.png)

Problems found in the live tests, and fixed:

- The Meta test account sent webhooks only to Meta's own viewer app. Fix: subscribe the app (`POST /<WABA_ID>/subscribed_apps`, see the demo steps).
- One Gemini call timed out (504) on "Je valide le devis 2". Fix: fixed phrases (confirm, cancel) no longer call the model, and a second model answers when the first one fails.
- `av` 19 breaks `faster-whisper`. Fix: `av` is pinned below 17. Whisper also invented text on silence; the VAD filter is now on.

Not tested yet (proposed steps):

- `terraform plan/apply` and the CI/CD pipeline below. They need a Google Cloud project.

## CI/CD (GitHub Actions)

The file below is a proposal and is not in `.github/workflows/`, so it does not run. It matches this repository: uv, ruff, pytest, Terraform in `infra/`, and the `Dockerfile`.

- **Events**: `pull_request` to `main` runs the checks. `push` to `main` runs the checks, then the deployment.
- **Jobs**: `test` (lint + tests) and `terraform` (fmt + validate) run in parallel. `deploy` needs both, and runs only on `main`.
- **Stop conditions**: a lint error, a failed test or an invalid Terraform file stops the pipeline. Then nothing is built or deployed.

```yaml
name: ci
on:
  pull_request:
    branches: [main]
  push:
    branches: [main]

concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v6
      - run: uv sync --frozen
      - run: uv run ruff check .
      - run: uv run pytest -q

  terraform:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: infra
    steps:
      - uses: actions/checkout@v4
      - uses: hashicorp/setup-terraform@v3
      - run: terraform fmt -check
      - run: terraform init -backend=false
      - run: terraform validate

  deploy:
    needs: [test, terraform]
    if: github.event_name == 'push' && github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    environment: production
    permissions:
      contents: read
      id-token: write   # Workload Identity Federation: no service account key in GitHub
    env:
      IMAGE: ${{ vars.GCP_REGION }}-docker.pkg.dev/${{ vars.GCP_PROJECT_ID }}/apps/whatsapp-assistants:${{ github.sha }}
    steps:
      - uses: actions/checkout@v4
      - uses: google-github-actions/auth@v2
        with:
          workload_identity_provider: ${{ vars.GCP_WIF_PROVIDER }}
          service_account: ${{ vars.GCP_DEPLOY_SA }}
      - uses: google-github-actions/setup-gcloud@v2
      - run: gcloud auth configure-docker ${{ vars.GCP_REGION }}-docker.pkg.dev --quiet
      - run: docker build -t "$IMAGE" . && docker push "$IMAGE"
      - uses: hashicorp/setup-terraform@v3
      - working-directory: infra
        run: |
          terraform init   # remote state in a GCS bucket (backend block added for production)
          terraform apply -auto-approve \
            -var project_id=${{ vars.GCP_PROJECT_ID }} \
            -var region=${{ vars.GCP_REGION }} \
            -var piolet_phone_number_id=${{ vars.PIOLET_PHONE_NUMBER_ID }} \
            -var image="$IMAGE"
      - run: curl --fail --retry 5 --retry-delay 5 "$(terraform -chdir=infra output -raw webhook_ex1 | sed 's#/ex1/webhook#/healthz#')"
```

## Limits and next steps

- **One instance.** Exercise 1 uses an in-process lock per client, and Cloud Run has `max_instance_count = 1`. For more instances, use `SELECT … FOR UPDATE` on the quote row in Postgres.
- **Message dedup happens before processing.** If the process stops in the middle of one message, that message is not processed again. A job queue (Cloud Tasks) with retries would fix this.
- **The 24-hour WhatsApp window.** All replies answer a client message, so no template is needed. The doctor alerts and any message that the business starts need an approved template outside that window.
- **Exercise 2 matches by the patient ID in the PDF.** Real lab PDFs need a better match (name and date of birth, or a lab ID). The rule stays the same: no single sure match, no file.
- **Health data.** Received results are kept in `data/received/` for the demo. In production, use a bucket with encryption, access logs and a retention period.
