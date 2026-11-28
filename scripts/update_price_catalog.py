"""Rebuild the price list bundled with the app from the public source (run before a release).

Usage: python scripts/update_price_catalog.py [downloaded source file]
       python scripts/update_price_catalog.py --add-rates [downloaded source file]
Without a file the public list is downloaded. ``--add-rates`` keeps every bundled price and only
adds the cache-write prices to rows whose three older prices still equal the source's (T-16).
"""

import json
import sys
from datetime import date
from pathlib import Path

from agent_dev.adapters import price_catalog as store
from agent_dev.domain import price_catalog


def add_rates(source):
    """The bundled rows with the cache-write prices of ``source`` where the period matches."""
    current = json.loads(store.BUNDLED.read_text(encoding="utf-8"))
    rows = price_catalog.valid_rows(current["rows"])
    fresh = [dict(r, valid_from=price_catalog.EPOCH) for r in price_catalog.from_source(source)]
    return current, price_catalog.with_write_rates(rows, fresh)


def main(argv):
    only_rates = "--add-rates" in argv
    argv = [a for a in argv if a != "--add-rates"]
    data = json.loads(Path(argv[1]).read_text(encoding="utf-8")) if len(argv) > 1 else store.download()
    if only_rates:
        value, rows = add_rates(data)
        write(dict(value, rows=rows))
        added = sum(all(n in r for n in price_catalog.WRITE_RATES) for r in rows)
        print(f"cache-write prices on {added} of {len(rows)} rows -> {store.BUNDLED}")
        return
    rows = price_catalog.merge([], price_catalog.from_source(data), date.today().isoformat())
    if price_catalog.models(rows) < store.MIN_MODELS:
        raise SystemExit("The source list has too few models; its format may have changed.")
    value = {
        "source": price_catalog.SOURCE_URL,
        "license": "MIT, Copyright (c) 2023 Berri AI (see price_catalog-LICENSE.txt)",
        "taken_on": date.today().isoformat(),
        "rows": rows,
    }
    write(value)
    print(f"{price_catalog.models(rows)} models -> {store.BUNDLED}")


def write(value):
    # One model per line, so a price change shows as a one-line diff.
    head = json.dumps({k: v for k, v in value.items() if k != "rows"}, ensure_ascii=False, indent=1)
    body = ",\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in value["rows"])
    store.BUNDLED.write_text(
        head[:-2] + ',\n "rows": [\n' + body + "\n ]\n}\n", encoding="utf-8", newline="\n"
    )


if __name__ == "__main__":
    main(sys.argv)
