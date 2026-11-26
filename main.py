"""Use the scraper straight from Python, no server needed.

    python main.py

Each call validates its params with the same schema the API uses (so the
defaults apply) and returns the same JSON the API does, except that a list
keeps its `pagination` block instead of next / previous links. The results
are written to output/*.json.
"""
import json
import os

from forexfactory import api, schemas
from schema_fields import load_query

os.makedirs("output", exist_ok=True)


def run(schema_cls, impl, **params):
    data, error = load_query(schema_cls, {k: str(v) for k, v in params.items()})
    if error:
        raise ValueError(error)
    return impl(**data)


def save(name, data):
    path = os.path.join("output", name)
    with open(path, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"saved {path}")


if __name__ == "__main__":
    # This week's economic calendar: every event with its currency, impact, time, actual, forecast and previous
    save("events_list.json", run(schemas.EventsListSchema, api.events_list))

    # One release in full (the US jobs report of Nov 6, 2026): its source, what it measures and past releases
    save("events_details.json", run(schemas.EventSchema, api.events_details, event='146914'))

    # Every past release of the same event, newest first: date, actual, forecast and revised value
    save("events_history.json", run(schemas.EventsHistorySchema, api.events_history, event='146914'))
