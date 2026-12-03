"""Reply to an independent health diagnostic through its retained conversation."""
import argparse
from .health_sidecar import diagnostic_sessions, reply_diagnostic


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", nargs="*", help="Message to send to the diagnostic")
    parser.add_argument("--incident", help="Incident ID (default: latest conversation)")
    parser.add_argument("--list", action="store_true", help="List available conversations")
    args = parser.parse_args()
    if args.list:
        for item in diagnostic_sessions():
            print(f"{item['incident']}  {item['model']}  {item.get('summary', '')}")
        return
    if not args.text:
        parser.error("supply a message or --list")
    try:
        raise SystemExit(reply_diagnostic(' '.join(args.text), args.incident))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
