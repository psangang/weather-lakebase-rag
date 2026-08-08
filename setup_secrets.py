"""
One-time setup: store the Massive API key and Lakebase connection URL in
Databricks secret scopes so lakebase.py / massive_client.py can resolve them
at runtime without anything sensitive living in code, .env, or app.yaml.

Run once from a Databricks notebook attached to any running cluster:
    %sh python setup_secrets.py

The weather pipeline itself needs no secret (NWS has no API key) - this
script only exists to support the base Massive/ticker endpoints this app
was extended from.
"""

import base64
from getpass import getpass

from databricks.sdk import WorkspaceClient

w = WorkspaceClient()


def _ensure_scope(scope: str):
    existing = {s.name for s in w.secrets.list_scopes()}
    if scope not in existing:
        w.secrets.create_scope(scope=scope)
        print(f"Created secret scope: {scope}")


def _put_secret(scope: str, key: str, value: str):
    _ensure_scope(scope)
    encoded = base64.b64encode(value.encode("utf-8")).decode("utf-8")
    w.secrets.put_secret(scope=scope, key=key, string_value=encoded)
    print(f"Stored secret {scope}/{key}")


def main():
    massive_key = getpass("Massive API key: ").strip()
    if massive_key:
        _put_secret("massive", "api-key", massive_key)

    lakebase_url = getpass("Lakebase connection URL: ").strip()
    if lakebase_url:
        _put_secret("database", "lakebase-url", lakebase_url)


if __name__ == "__main__":
    main()
