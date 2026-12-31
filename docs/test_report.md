# Test report

Run on 31 December 2026 on a laptop with an i3-6006U and 4 GB of RAM, Ubuntu 26.04 under WSL2, Docker 29.1.3, Python 3.13 and PostgreSQL 17.12 in containers.

## Automated tests

`make test`: **122 passed**, in under a minute. They use a separate PostgreSQL database that is created and dropped by the run.

| File | Tests | Covers |
|---|---|---|
| `test_scoring.py` | 16 | Twelve hand-scored cases including 70/69 and 40/39 points, reasons, no effect of personal attributes |
| `test_api.py` | 53 | Invalid data, review cases, resends, 24 simultaneous identical requests, 24 simultaneous double submissions, access key, metrics, database outage, migration |
| `test_sync.py` | 22 | Mapping, retries, limits, interruption at three points, lost lease, four parallel workers, wrong account, logs without secrets |
| `test_hubspot_contract.py` | 31 | Paths and bodies of the HubSpot requests, error classes, unknown pipeline and stage, refusal of production accounts, smoke test logic, duplicate check of the batch test |

The database outage test replaces the database call with an error. The database was not actually stopped.

## Three levels of evidence

| Level | What it proves | Done |
|---|---|---|
| Mock CRM | The queue, retries and duplicate handling work end to end | Yes |
| Imitation HubSpot server in the tests | The adapter sends what the documentation describes and handles the documented errors | Yes |
| Real HubSpot test account | The integration works with HubSpot itself | Yes, a small batch without failures: [test run](hubspot_test_run.md) |

Before that, one read request was sent with a made-up key. HubSpot answered 401, the adapter classed it as `auth` and stopped.

## Runs on the real stack

- `make demo`: 200 of 200 answers as annotated, 130 leads synced, 55 companies, 125 contacts and 80 deals in the mock CRM, exactly as expected. 24 injected failures were recovered up to that point, 29 by the end of the demo.
- Worker killed with `SIGKILL` while it held a job: after a restart the queue emptied within 170 seconds, most of it waiting for the lease to expire. All 130 leads of that run arrived, again with 55, 125 and 80 objects.
- `docker compose logs` contained neither the operator key nor an example address.

## Benchmark

`make benchmark`, three runs, eight concurrent senders, every 25th mock write failing. See the table in the [README](../README.md#results) and the [raw file](examples/benchmark.json).

- `as_annotated` compares each answer with the annotation in the data set.
- `category_precision` covers 145 answers with a known category, 15 of them resends.
- `crm_objects` is counted in the mock CRM's own tables, not in the app's links.
- Sending got slower from run to run (6.6 to 11.6 seconds). I did not look into the cause; the laptop was close to its limits.

## Found and fixed on the way

- Blank optional text fields caused a server error instead of being accepted, because a length limit was applied to an empty value. 13 tests failed until the order of the checks was corrected.
- The setup script assumed the name of a HubSpot property group that the documentation does not mention. It now reads the group from an existing property.

## Not tested

- Real HubSpot failures: rate limits, outages, search delay
- A HubSpot account with its own automations
- Load beyond 200 submissions at a time
- Opening the CSV files in Power BI itself
