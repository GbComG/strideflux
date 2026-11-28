from time import perf_counter

entry_started = perf_counter()

from app.desktop import main

if __name__ == "__main__":
    raise SystemExit(main(entry_started))
