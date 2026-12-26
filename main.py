"""Safe migration point between the OAuth and delivery changes."""


def main() -> int:
    print("Local preview only. Gmail delivery is disabled during the OAuth upgrade.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
