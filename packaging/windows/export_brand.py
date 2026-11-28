"""Export the supplied RunnerData artwork as Windows and splash assets."""
import argparse
from pathlib import Path

from PIL import Image


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with Image.open(args.source) as source:
        logo = source.convert("RGBA")
        if logo.width != logo.height:
            raise ValueError("The original brand artwork must be square")
        logo.save(args.output / "RunnerData.ico", sizes=[
            (16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48),
            (64, 64), (96, 96), (128, 128), (256, 256),
        ])
        for size in (72, 96, 120, 144, 180, 216):
            logo.resize((size, size), Image.Resampling.LANCZOS).save(args.output / f"logo-{size}.png")


if __name__ == "__main__":
    main()

