# CRM mapping

Based on the HubSpot developer documentation as read on 31 December 2026, API version `2026-09`.

## Objects

| Object | Meaning | Found by | Written |
|---|---|---|---|
| Company | The organisation | `ilm_company_key`, then `domain` | `name`, `domain`, `country`, `ilm_company_key` |
| Contact | The person | `email` | `email`, `firstname`, `lastname`, `country` |
| Deal | One sales opportunity | `ilm_lead_key` | `dealname`, `pipeline`, `dealstage`, `description`, `ilm_lead_key` |

Associations: contact to company, deal to contact, deal to company. HubSpot makes each one readable from both sides.

The two `ilm_` fields are custom properties with `hasUniqueValue`. HubSpot then refuses a second record with the same value, and the record can be read directly by that value.

## Order of calls

1. Company: read by key, else search by domain, else create.
2. Contact: upsert by email.
3. Associate contact and company.
4. Deal, for HOT and WARM leads: read by key, else create. An existing deal is left alone, so a stage chosen by a colleague survives.
5. Associate the deal with the contact and the company.

The company comes first because HubSpot can be set to create companies from the email domains of new contacts.

| Call | Endpoint |
|---|---|
| Account type and number | `GET /account-info/2026-09/details` |
| Pipelines and stages | `GET /crm/pipelines/2026-09/deals` |
| Read by key | `GET /crm/objects/2026-09/{object}/{value}?idProperty={key}` |
| Search company | `POST /crm/objects/2026-09/companies/search` |
| Create | `POST /crm/objects/2026-09/{object}` |
| Upsert contact | `POST /crm/objects/2026-09/contacts/batch/upsert` |
| Change stage | `PATCH /crm/objects/2026-09/deals/{id}` |
| Associate | `PUT /crm/objects/2026-09/{from}/{id}/associations/default/{to}/{id}` |

## Pipeline stages

The local stages are `new`, `demo_scheduled`, `proposal`, `won` and `lost`. HubSpot stage IDs differ between accounts, so none are written in the code. `make hubspot-discover` lists them, and `HUBSPOT_STAGE_MAP` connects the two. The worker refuses to start writing while a stage is missing or unknown.

## Errors

| Answer | Class | Reaction |
|---|---|---|
| Timeout, lost connection, 408, 423, 477, 5xx | `temporary` | Retry |
| 429 | `rate_limit` | Retry, pause the worker |
| 401, 403 | `auth` | Fail, stop writing, a person has to act |
| Wrong account, pipeline or stage | `config` | Stop writing |
| Any other 4xx, or a refused entry in a 207 | `invalid` | Fail |

After fixing the cause, `make requeue` puts failed jobs back.

`Retry-After` is used when it is present. HubSpot documents it for 477 but not for 429, so without it the worker waits ten seconds, or an hour if the daily limit is reached.

## Known limits of the API

- The search index can lag behind, and allows five requests per second. It is therefore only used to find companies created by others.
- If two records with the same domain already exist, the oldest one is used. Nothing is merged.
- HubSpot does not support partial contact upserts by email. The adapter sends every value it has and leaves out empty ones. How the account treats the omitted ones is something to look at in the smoke test.
- If a linked record is deleted in HubSpot, the next association fails as `invalid`. The app does not recreate it.
