# HubSpot setup

The project works without this. Follow it only to try the real adapter.

**Status:** these steps come from the HubSpot documentation and the commands exist, but nobody has completed them with a real account for this project yet. Without a key the commands stop with a message. With a made-up key, HubSpot's server answered 401 and the adapter stopped as intended.

## 1. Create a test account

Use a separate [developer test account](https://developers.hubspot.com/docs/getting-started/account-types). It is free and isolated from real CRM data.

1. Sign in to HubSpot and open **Development**.
2. Go to **Testing > Test Accounts** and choose **Create developer test account**.
3. Open the new account and note its account number (Hub ID).

Test accounts expire after 90 days without API calls.

## 2. Create a key with few rights

Inside the **test account**, create a [service key](https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/account-service-keys): **Development > Keys > Service keys > Create service key**. If the test account does not offer service keys, a private app with a static token accepts the same scopes.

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

Things worth looking at in the account afterwards:

- Was an extra company created automatically for a contact?
- Is the subdomain in `domain` stored as sent?
- Were the `example.com` addresses accepted?

## 6. Sync the leads (optional)

Set `CRM_BACKEND=hubspot` and run `make up`. From then on, new accepted leads go to the test account. `make demo` compares its result with the mock tables, so it stays a mock-only command.

Set `CRM_BACKEND=mock` and run `make up` to go back.
