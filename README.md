# Intelligent CRM and Lead Management

A small B2B software company gets demo requests through a web form. Before a request is useful in the CRM, someone has to check it, notice that the same person already wrote last week, judge how urgent it is, and type it in. This project automates those steps and hands the unclear cases to a person.

It is a personal prototype built on synthetic data. No real customer has ever used it, and the figures below say nothing about sales performance.

"Intelligent" refers to the qualification rules. They are plain, documented points, not a trained model, and no language model is involved.

## What it does

- Accepts leads on `POST /leads`, repairs sloppy input and refuses invalid data with clear codes.
- Recognises resends and double submissions, also when they arrive at the same moment.
- Scores each lead from 0 to 100, sorts it into HOT, WARM or COLD, and says why.
- Holds uncertain leads for a person. They do not reach the CRM on their own.
- Creates or finds the company, contact and deal in the CRM, links them, and retries after failures without creating duplicates.
- Produces an HTML dashboard and CSV totals.

```mermaid
flowchart LR
    F[Web form] -->|POST /leads| A[FastAPI]
    A --> C{Check, score,<br/>look for duplicates}
    C -->|invalid| X[422, codes only]
    C -->|known| Y[200 replay or 409]
    C -->|uncertain| R[Review by a person]
    C -->|clear| Q[(PostgreSQL<br/>leads and queue)]
    R -->|approved| Q
    Q --> W[Sync worker<br/>with retries]
    W --> M[MockCRM<br/>default, local]
    W -.->|opt-in| H[HubSpot<br/>test account only]
    Q --> D[Dashboard and CSV]
```

## What has been checked, and what has not

| Part | Status |
|---|---|
| Intake, scoring, queue, retries, reporting | Run for real against PostgreSQL |
| Sync with the mock CRM | Run for real. The mock is a local stand-in, not HubSpot |
| HubSpot adapter | Requests tested against an imitation server written from the public docs |
| HubSpot with a real test account | Run for real on 31 December 2026: 20 companies, 20 contacts and 16 deals, no duplicates after three runs. [Details](docs/hubspot_test_run.md) |
| Retries during a real HubSpot outage or rate limit | **Not seen.** HubSpot never failed during the test |

The deals in the HubSpot test account after the runs, all fictional:

![List of deals in HubSpot: company and product, deal stage, 19 deals in total](docs/images/hubspot-deals-1.png)

## Try it

You need Docker with Compose and `make`, on Linux, macOS or WSL2. Developed on Ubuntu 26.04 under WSL2 on a laptop with 4 GB of RAM.

```bash
make demo    # builds, starts, sends 200 synthetic submissions, prints the result
make test    # all tests, on a throwaway database
make down    # stops everything and keeps the data
```

`make demo` creates `.env` with random local secrets, so there is nothing to configure. Afterwards open `reports/dashboard.html`. The API documentation is at http://127.0.0.1:8000/docs.

![Dashboard after the demo](docs/images/dashboard.png)

The demo makes every 25th write to the mock CRM fail on purpose: rate limit, outage, or a lost answer after a successful write. The dashboard shows those attempts. To send the data again from scratch, run `make destroy` first, which deletes the local database.

### Sending a lead by hand

```bash
curl -i http://127.0.0.1:8000/leads -H 'Content-Type: application/json' -d '{
  "lead_id": "README-0001", "submitted_at": "2026-12-31T09:00:00+01:00",
  "first_name": "Mira", "last_name": "Costa", "email": "mira@oakmere.example.com",
  "company_name": "Oakmere", "company_domain": "oakmere.example.com", "country": "DE",
  "team_size": 80, "product_interest": "analytics", "message": "What is the pricing?",
  "source": "referral", "requested_demo": true, "consent_to_processing": true}'
```

```json
{"lead_id": "README-0001", "outcome": "accepted", "replayed": false, "score": 95, "category": "HOT",
 "score_reasons": ["+30 asked for a demo", "+20 interest in analytics", "+20 team of 80",
                   "+10 came from referral", "+10 5 of 5 optional details given",
                   "+5 message mentions a purchase topic"],
 "review_codes": [], "errors": []}
```

| Status | Meaning |
|---|---|
| 201 | Accepted and queued for the CRM |
| 202 | Stored, waiting for a person |
| 200 | This exact submission was stored before, same answer again |
| 409 | `duplicate`: same person, same product. `conflict`: `lead_id` reused with other data |
| 422 | Invalid. The answer lists fields and codes; the data is not kept |
| 503 | Database unavailable. Safe to resend with the same `lead_id` |

The other endpoints contain personal data or change something, so they need the key from `.env`:

```bash
KEY=$(grep ^OPERATOR_API_KEY= .env | cut -d= -f2)
curl -H "X-API-Key: $KEY" http://127.0.0.1:8000/leads/README-0001
curl -H "X-API-Key: $KEY" http://127.0.0.1:8000/metrics
```

`POST /leads/{id}/review` with `{"decision": "approve"}` or `"reject"` settles a review case. `POST /leads/{id}/stage` with `{"stage": "demo_scheduled"}` moves a deal.

## Scoring

| Answer | Points |
|---|---|
| Asked for a demo | 30 |
| Product: analytics or automation / integrations / other | 20 / 10 / 0 |
| Team: 200+ / 50+ / 10+ / 1+ | 25 / 20 / 10 / 3 |
| Source: referral / website / webinar, event / newsletter | 10 / 8 / 5 / 2 |
| Optional details given, five at most | 2 each |
| Message mentions a purchase topic such as pricing or a trial | 5 |

HOT starts at 70 and WARM at 40. I chose the weights by hand for this demo; a real team would have to check them against its own closed deals. HOT and WARM leads get a deal, COLD leads only a company and a contact. Names and the value of the country are not scored.

## Results

Three benchmark runs with 200 submissions each on the laptop above, with injected failures. The CRM is the **mock**, a table in the same database, so the times say nothing about HubSpot. Raw figures: [benchmark.json](docs/examples/benchmark.json).

| | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Submissions answered as annotated | 200/200 | 200/200 | 200/200 |
| Duplicates blocked | 20/20 | 20/20 | 20/20 |
| Leads synced | 130/130 | 130/130 | 130/130 |
| Companies, contacts, deals created | 55, 125, 80 | 55, 125, 80 | 55, 125, 80 |
| Failed attempts recovered | 24 | 24 | 24 |
| `POST /leads` p50 / p95 | 275 / 422 ms | 321 / 615 ms | 450 / 760 ms |
| Until the queue was empty | 35.8 s | 32.4 s | 38.6 s |

The categories also matched the annotations every time. That shows the rules do what they were written to do on data built for them. It does not show that a HOT lead really buys.

## Limits

- HubSpot was only tested with a free developer test account and a small batch.
- Only reserved domains such as `example.com` are accepted. This keeps real people out, and it would have to change for real use.
- `POST /leads` has no login and no rate limit. It is bound to localhost and expects a form back end in front of it.
- Review and stage changes are API calls. There is no screen for them.
- Records deleted by hand in the CRM are not recreated, and changes made in the CRM do not flow back.
- There is no automatic deletion of old leads, see [governance](docs/governance.md).

## More

- [Architecture](docs/architecture.md): data model, duplicate handling, queue
- [CRM mapping](docs/crm_mapping.md): objects, fields, associations, error classes
- [HubSpot setup](docs/setup_hubspot.md): test account, scopes, commands
- [HubSpot test run](docs/hubspot_test_run.md): what happened in a real test account
- [Governance](docs/governance.md): personal data, human decisions
- [Test report](docs/test_report.md): what ran, and what did not
- [Interview walkthrough](docs/interview_walkthrough.md)
