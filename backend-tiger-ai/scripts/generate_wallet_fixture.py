"""Regenerate the frozen synthetic 1000-record fixture; never connect to a database."""

import argparse
from pathlib import Path
from data_etl.synthetic import SEED, write_dataset


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    manifest = write_dataset(Path(__file__).resolve().parents[1], args.seed)
    print(
        {
            k: manifest[k]
            for k in [
                "dataset_version",
                "seed",
                "record_count",
                "wallet_count",
                "group_record_counts",
                "wallets_sha256",
            ]
        }
    )


if __name__ == "__main__":
    main()
