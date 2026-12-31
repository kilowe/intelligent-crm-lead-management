# HubSpot setup

The project works without this. Follow it only to try the real adapter.

**Status:** completed with a real developer test account on 31 December 2026, see [the test run](hubspot_test_run.md).

## 1. Create a test account

Use a separate [developer test account](https://developers.hubspot.com/docs/getting-started/account-types). It is free and isolated from real CRM data.

1. Sign in to HubSpot and open **Development**.
2. Go to **Testing > Test Accounts** and choose **Create developer test account**.
3. Open the new account and note its account number (Hub ID).

Test accounts expire after 90 days without API calls.

## 2. Create a key with few rights

Inside the **test account**, create a [service key](https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/account-service-keys): **Development > Keys > Service keys > Create service key**. If the menu does not load, `https://app-eu1.hubspot.com/service-keys/<account number>` opened the page directly for an account in the EU. HubSpot does not document that address.

| Scope | Needed for |
|---|---|
| `crm.objects.companies.read`, `crm.objects.companies.write` | Companies |
| `crm.objects.contacts.read`, `crm.objects.contacts.write` | Contacts |
| `crm.objects.deals.read`, `crm.objects.deals.write` | Deals and pipelines |
| `crm.schemas.companies.read`, `crm.schemas.companies.write` | Creating the company key, once |
| `crm.schemas.deals.read`, `crm.schemas.deals.write` | Creating the deal key, once |

The four `crm.schemas` scopes can be removed after step 4.

## 3. Fill in `.env`

Edit the file yourself. Do not paste the key into a chat, an issue or a commit. Git ignores `.env`.

```bash
HUBSPOT_TOKEN=...
HUBSPOT_PORTAL_ID=...
```

Then list the pipelines. This only reads:

```bash
make hubspot-discover
```

Copy the IDs it prints:

```bash
HUBSPOT_PIPELINE_ID=...
HUBSPOT_STAGE_MAP={"new":"...","demo_scheduled":"...","proposal":"...","won":"...","lost":"..."}
```

## 4. Create the two key fields

```bash
make hubspot-setup
```

## 5. Run the smoke test

```bash
make hubspot-smoke PORTAL=<account number>
```

It writes two companies, three contacts and three deals, all fictional, then does it again and checks that the IDs stay the same and the associations exist. It prints IDs, never the key. Nothing is deleted, so the records stay in the account. No email is sent by this project.

It refuses to run if the number you type, the number in `.env` and the number HubSpot reports are not the same, or if HubSpot does not call the account `DEVELOPER_TEST` or `SANDBOX`.

## 6. Send a batch through the whole application

```bash
make hubspot-demo PORTAL=<account number>
```

It sends 36 fictional submissions through the API and the worker, then counts what HubSpot stores. You can run it again, also after `make destroy`: the numbers in HubSpot must not change. Run `make up` afterwards to go back to the mock.

## 7. Sync your own leads (optional)

Set `CRM_BACKEND=hubspot` and run `make up`. From then on, new accepted leads go to the test account. `make demo` compares its result with the mock tables, so it stays a mock-only command.

Set `CRM_BACKEND=mock` and run `make up` to go back.
