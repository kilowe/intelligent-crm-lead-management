# Interview walkthrough

## In one minute

"It is a prototype for incoming demo requests. An API checks each request, recognises duplicates, scores it with fixed rules and puts it in a queue in PostgreSQL. A worker writes company, contact and deal to a CRM and copes with outages and rate limits. By default the CRM is a local mock. There is a HubSpot adapter too, tested against an imitation of the documented API, but not yet against a real account."

## Five-minute demo

1. `make demo`, then show the 200 answers and that the CRM contains exactly the expected number of objects despite the injected failures.
2. Open `reports/dashboard.html`. Point out the failed attempts and the 100% sync rate next to them.
3. Send the README request twice. First 201, then 200 with the same answer.
4. Send it with a new `lead_id`: 409, same person and product.
5. Show `find_or_create_deal` in `app/crm/hubspot.py` and explain the lost answer.

## Questions to expect

**Why a CRM and not just a database?**
A database stores rows. A CRM adds what sales people work with: a history per customer, pipelines, tasks, permissions. Here PostgreSQL holds the technical state (queue, attempts, IDs) and the CRM holds the business view.

**Contact, company, deal?**
A contact is a person, a company the organisation, a deal one concrete sales opportunity. One company has many contacts, and one contact can have several deals, for example for two products.

**What are associations for?**
They link the records. Without them a sales person sees a deal but not whom to call. They are separate calls in this project, and repeating them does no harm.

**How does the scoring work? Is it AI?**
No. Fixed points per answer, with thresholds at 70 and 40, and every point is explained in the answer. With no real outcomes to learn from, a trained model would only learn my own assumptions.

**What does the 100% match in the benchmark mean?**
That the rules are implemented as specified. The test data was built from the same idea of HOT and COLD, so it is no proof of business value.

**What is idempotence here?**
Doing it twice has the same effect as doing it once. At the entrance, `lead_id` and unique indexes take care of it. At the CRM, unique keys do.

**The CRM created the deal but the answer got lost. What now?**
The attempt counts as failed. The next one starts by reading the deal with its `ilm_lead_key`, finds it and carries on. A search would be less reliable because its index can lag.

**How do you handle the rate limit?**
On 429 the worker waits for as long as the CRM asks, or ten seconds, or an hour for the daily limit. It pauses completely, because the limit belongs to the account.

**Why not retry a 401?**
Because waiting does not repair a key. The worker stops, the other leads stay in the queue, and a person fixes the key.

**What happens if the worker crashes?**
Its lease expires after three minutes and the job is done again. I killed the worker with `SIGKILL` in the middle of a sync to check: every lead arrived once.

**Why is the mock not proof that HubSpot works?**
The mock and the imitation server only know what I read in the documentation. Real accounts have settings, automations and undocumented behaviour. That is why I also ran it against a real test account: three runs, the last one with an empty local database, and no duplicates. HubSpot never failed during those runs, so the retries are still only proven with the mock.

**What must stay with people?**
Uncertain leads, stage changes, and whether somebody is contacted.

**What would you do next?**
Add a small review screen, then retention rules and user accounts.
