"""Run reproducible recommendation scenarios using the synthetic catalog."""

from pathlib import Path

from catalog import LocalCatalog, card
from recommendations import parse_options, rank, FILTER_FIELDS

FIXTURES = Path(__file__).with_name("fixtures") / "cinematica.json"


def main():
    records = list(LocalCatalog(FIXTURES).records.values())
    cases = [
        ("Solo director and decade", [{"director": "sam ito"}],
         'era=1990s runtime=105', (), ()),
        ("Discovery outside drama", [{"genre": "drama"}],
         "discovery=on diversity=on", ("local:movie:1",), ("drama",)),
        ("Group overlap", [{"genre": "drama"}, {"genre": "comedy"}],
         "type=movie runtime=110", (), ()),
    ]
    for label, profiles, filters, seen, familiar in cases:
        print(label)
        options = parse_options(filters, FILTER_FIELDS)
        for record, reasons in rank(records, profiles, options, seen=seen, familiar_genres=familiar):
            print(f"  {card(record)} · {', '.join(reasons)}")


if __name__ == "__main__":
    main()
