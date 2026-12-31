# Governance

## Personal data

- The project only accepts reserved domains (`example.com`, `.test` and similar). Real addresses are refused.
- A lead without consent is refused and not stored.
- An invalid submission leaves its `lead_id`, if well formed, and error codes. Nothing else is kept.
- Logs and the sync journal contain job numbers, states, error classes, HTTP codes and HubSpot correlation IDs. CRM error messages are dropped because they can quote submitted values.
- The dashboard and the CSV files contain totals only. A total of one can still point to a person in a small data set, so real use would need a minimum group size.
- The lead's message is copied into the deal description. Real use should question whether that is necessary.

There is no automatic deletion and no export for a single person. Both would be required before handling real data, together with a legal basis, a retention period and access per user instead of one shared key.

## Who decides

The software sorts and copies. People decide about uncertain leads, about stage changes, and about contacting anybody. The project sends no messages.

The score uses what the person typed into the form about their request and team. Names, addresses and the value of the country have no effect, and a test checks this. Nothing is inferred about a person. A low score only means that no deal is created automatically; the contact is still in the CRM.

The weights are assumptions. Before real use they need a check against actual outcomes, and a regular look at whether some groups of companies always end up COLD.

## Access

- The HubSpot key is read from the environment, sent only to `api.hubapi.com`, and never logged.
- Writes are refused unless HubSpot itself reports a test account or sandbox with the expected number.
- The code contains no delete call.
- Tests run in a container that receives no HubSpot settings.

## No language model

A model could summarise messages. It was left out because no key was available to run and test it, and because the rules work without it. If it is added, its output should be validated, shown to a person, and never decide on contacting anybody.
