"""An in-memory imitation of the HubSpot endpoints we call, built from the public docs.

It checks our requests and lets the sync run over HTTP. It is not evidence that the real
service behaves the same way: only scripts/hubspot_smoke_test.py can show that.
"""

import itertools
import json
import re

import httpx

PORTAL = "4242"
TOKEN = "fake-token-for-tests"
STAGE_MAP = {"new": "s1", "demo_scheduled": "s2", "proposal": "s3", "won": "s4", "lost": "s5"}
KEYS = {"companies": "ilm_company_key", "deals": "ilm_lead_key", "contacts": "email"}


class FakeHubSpot:
    def __init__(self):
        self.account_type = "DEVELOPER_TEST"
        self.portal = PORTAL
        self.stages = list(STAGE_MAP.values())
        self.objects = {"companies": {}, "contacts": {}, "deals": {}}
        self.associations = set()
        self.properties = {
            ("companies", "domain"): {"name": "domain", "groupName": "company_group"},
            ("deals", "dealname"): {"name": "dealname", "groupName": "deal_group"},
        }
        self.calls: list[tuple[str, str, dict | None]] = []
        # (method, path fragment) -> responses to give instead of the normal one.
        # "lost" performs the write and then drops the connection.
        self.script: dict[tuple[str, str], list] = {}
        self._ids = itertools.count(1001)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def writes(self) -> list[tuple[str, str, dict | None]]:
        return [c for c in self.calls if c[0] != "GET" and not c[1].endswith("/search")]

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.hubapi.com" and request.url.scheme == "https"
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append((request.method, path, body))
        if request.headers["Authorization"] != f"Bearer {TOKEN}":
            return error(401, "INVALID_AUTHENTICATION")
        for (method, fragment), planned in self.script.items():
            if planned and method == request.method and fragment in path:
                step = planned.pop(0)
                if step == "lost":
                    self.route(request, path, body)
                    raise httpx.ReadTimeout("no answer", request=request)
                if step is not None:
                    return step
        return self.route(request, path, body)

    def route(self, request: httpx.Request, path: str, body: dict | None) -> httpx.Response:
        method = request.method
        if (method, path) == ("GET", "/account-info/2026-09/details"):
            return httpx.Response(200, json={"portalId": int(self.portal), "accountType": self.account_type})
        if (method, path) == ("GET", "/crm/pipelines/2026-09/deals"):
            stages = [{"id": s, "label": s, "displayOrder": i} for i, s in enumerate(self.stages)]
            return httpx.Response(200, json={"results": [{"id": "p1", "label": "Sales", "stages": stages}]})
        if match := re.fullmatch(r"/crm/properties/2026-09/(\w+)(?:/(\w+))?", path):
            kind, name = match.groups()
            if method == "POST":
                self.properties[(kind, body["name"])] = body
                return httpx.Response(201, json=body)
            found = self.properties.get((kind, name))
            return httpx.Response(200, json=found) if found else error(404, "OBJECT_NOT_FOUND")
        if (method, path) == ("POST", "/crm/objects/2026-09/contacts/batch/upsert"):
            return self.upsert(body)
        if (method, path) == ("POST", "/crm/objects/2026-09/companies/search"):
            wanted = body["filterGroups"][0]["filters"][0]
            assert (wanted["propertyName"], wanted["operator"]) == ("domain", "EQ")
            hits = [
                o
                for o in self.objects["companies"].values()
                if o["properties"].get("domain") == wanted["value"]
            ]
            return httpx.Response(200, json={"total": len(hits), "results": hits[: body["limit"]]})
        if match := re.fullmatch(r"/crm/objects/2026-09/(companies|deals)", path):
            assert method == "POST"
            return self.create(match[1], body["properties"])
        if match := re.fullmatch(r"/crm/objects/2026-09/(\w+)/(\w+)/associations/default/(\w+)/(\w+)", path):
            assert method == "PUT"
            a, a_id, b, b_id = match.groups()
            if a_id not in self.objects[a] or b_id not in self.objects[b]:
                return error(404, "OBJECT_NOT_FOUND")
            self.associations |= {(a, a_id, b, b_id), (b, b_id, a, a_id)}
            return httpx.Response(200, json={"status": "COMPLETE", "results": []})
        if match := re.fullmatch(r"/crm/objects/2026-09/(\w+)/(\w+)/associations/(\w+)", path):
            results = [{"toObjectId": t[3]} for t in self.associations if t[:3] == match.groups()]
            return httpx.Response(200, json={"results": results})
        if match := re.fullmatch(r"/crm/objects/2026-09/(\w+)/([^/]+)", path):
            return self.one(request, match[1], match[2], body)
        return error(404, "NO_SUCH_ENDPOINT")

    def by_key(self, kind: str, value: str) -> dict | None:
        return next(
            (o for o in self.objects[kind].values() if o["properties"].get(KEYS[kind]) == value), None
        )

    def create(self, kind: str, properties: dict) -> httpx.Response:
        if self.by_key(kind, properties.get(KEYS[kind], "")):
            return error(400, "VALIDATION_ERROR")
        if kind == "deals" and properties["dealstage"] not in self.stages:
            return error(400, "VALIDATION_ERROR")
        record = {"id": str(next(self._ids)), "properties": dict(properties)}
        self.objects[kind][record["id"]] = record
        return httpx.Response(201, json=record)

    def upsert(self, body: dict) -> httpx.Response:
        (entry,) = body["inputs"]
        assert entry["idProperty"] == "email"
        found = self.by_key("contacts", entry["id"])
        if found:
            found["properties"].update(entry["properties"])
            return httpx.Response(200, json={"status": "COMPLETE", "results": [found | {"new": False}]})
        created = self.create("contacts", {"email": entry["id"], **entry["properties"]}).json()
        return httpx.Response(200, json={"status": "COMPLETE", "results": [created | {"new": True}]})

    def one(self, request: httpx.Request, kind: str, ref: str, body: dict | None) -> httpx.Response:
        if key := request.url.params.get("idProperty"):
            assert key == KEYS[kind]
            record = self.by_key(kind, ref)
        else:
            record = self.objects[kind].get(ref)
        if record is None:
            return error(404, "OBJECT_NOT_FOUND")
        if request.method == "PATCH":
            record["properties"].update(body["properties"])
        return httpx.Response(200, json=record)


def error(status: int, category: str, headers: dict | None = None, **extra) -> httpx.Response:
    body = {
        "status": "error",
        "category": category,
        "message": "mira@oakmere.example.com was refused",  # must never show up in our logs
        "correlationId": "a43683b0-5717-4ceb-80b4-104d02915d8c",
        **extra,
    }
    return httpx.Response(status, json=body, headers=headers)
