# Run against a real HubSpot account

On 31 December 2026 the application wrote to a real, empty HubSpot developer test account in the EU region. All
companies, people and deals are fictional. The account is a free test account, not a production system.

Repeat it with the steps in [setup_hubspot.md](setup_hubspot.md).

## 1. Account check, read-only

`make hubspot-discover` reported account type `DEVELOPER_TEST` and the standard sales pipeline. The local stages were
mapped like this:

| Local stage | HubSpot stage |
|---|---|
| `new` | Qualified To Buy |
| `demo_scheduled` | Presentation Scheduled |
| `proposal` | Contract Sent |
| `won` / `lost` | Closed Won / Closed Lost |

`make hubspot-setup` then created the two unique key fields.

## 2. Smoke test: the adapter alone, twice

```text
second pass returned the same IDs: True
SMOKE-0001 company=484187748595 contact=966944120057 deal=559506001109 {'contact->company': True, 'deal->contact': True, 'deal->company': True}
SMOKE-0002 company=484187748595 contact=966937308353 deal=559581332725 {'contact->company': True, 'deal->contact': True, 'deal->company': True}
SMOKE-0003 company=484139197640 contact=966958834911 deal=559493583043 {'contact->company': True, 'deal->contact': True, 'deal->company': True}
PASSED
```

## 3. The whole application, three times

`make hubspot-demo` sends 36 submissions through the API, the queue and the worker: new leads, a second product for a
known person, double submissions, exact resends, unclear cases and invalid data. Then it reads all records back from
HubSpot and counts them.

| | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Local database | empty | kept from run 1 | **deleted before the run** |
| Answers as annotated | 36 of 36 | 36 of 36 | 36 of 36 |
| Leads synced / failed | 24 / 0 | 24 / 0 (nothing new) | 24 / 0 |
| Companies in HubSpot (expected 20) | 20 | 20 | 20 |
| Contacts in HubSpot (expected 20) | 20 | 20 | 20 |
| Deals in HubSpot (expected 16) | 16 | 16 | 16 |
| Records kept their HubSpot IDs | first run | yes | yes |

Run 3 is the hard one. The application had forgotten everything, found its records in HubSpot by their unique keys and
linked to them again instead of creating new ones.

Output of run 3:

```text
answers: {'accepted': 27, 'review': 3, 'invalid': 3, 'duplicate': 3}
as annotated: 36 of 36
sync jobs: {'pending': 0, 'synced': 24, 'retry': 0, 'failed': 0, 'review': 3, 'cancelled': 0} failed attempts: {}
company  in HubSpot  20  expected  20  before this run 20
contact  in HubSpot  20  expected  20  before this run 20
deal     in HubSpot  16  expected  16  before this run 16
records from earlier runs kept their IDs: True
deals by stage: {'qualifiedtobuy': 10, 'closedwon': 3, 'presentationscheduled': 3, 'closedlost': 3}
all records in the account: {'companies': 22, 'contacts': 25, 'deals': 19}
PASSED
```

The totals of the account include the smoke test and two sample contacts that HubSpot puts into every new account.

## 4. What HubSpot shows

The first and the last deals in the list. HubSpot counts 19: 16 from the batch and 3 from the smoke test.

![First deals in the HubSpot list, 19 in total](images/hubspot-deals-1.png)

![Last deals in the HubSpot list, including the smoke test](images/hubspot-deals-2.png)

Two entries can look alike without being duplicates. "Smoke One" has two deals because two different people from that
company wrote (`SMOKE-0001` and `SMOKE-0002`). The amount is empty because the application does not estimate one.

## What it answered

- HubSpot accepted `example.com` addresses and stored the subdomains as sent.
- No extra companies were created automatically: 20 from the batch, 2 from the smoke test, 22 in total.
- The three unclear and three invalid submissions did not reach HubSpot.

## What it does not show

- **HubSpot never failed in these runs.** No rate limit, timeout or outage happened, so the retries are still only
  proven with the mock and the imitation server.
- 24 leads and one worker are a small, slow test. Speed was not measured.
- After a lost local database, a deal starts again at `new` on the local side. HubSpot keeps its stage until somebody
  moves the deal, and the next move then overwrites it. In run 3 the script made the same moves again, so the result
  was the same.
- A developer test account has none of the automations a real company would have.
