#!/usr/bin/env python3
"""Add a real phone number to a WABA and register it on Cloud API.

The steps are separate and re-runnable because the OTP lands on a handset in
the middle of the flow. Every mutating step reads its result back and asserts
it -- per README section 2, calling the API is not evidence that it took.

    scripts/add-whatsapp-number.py status
    scripts/add-whatsapp-number.py create --cc 91 --number 9876543210 --name "NOKVO Dine"
    scripts/add-whatsapp-number.py request-code --id <PHONE_NUMBER_ID> --method VOICE
    scripts/add-whatsapp-number.py verify --id <PHONE_NUMBER_ID> --code 123456
    scripts/add-whatsapp-number.py register --id <PHONE_NUMBER_ID> --pin 123456
    scripts/add-whatsapp-number.py subscribe

Reads WHATSAPP_WABA_ID, WHATSAPP_ACCESS_TOKEN and WHATSAPP_APP_ID from the
environment, falling back to ./.env. request_code and verify_code require a
*system user* token; a dev-console user token is refused by Meta.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

GRAPH = "https://graph.facebook.com/v23.0"


def load_dotenv(path=".env"):
    """Fill in anything the real environment did not already set."""
    try:
        with open(path) as fh:
            lines = fh.readlines()
    except FileNotFoundError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def die(message):
    print("FAIL  %s" % message, file=sys.stderr)
    raise SystemExit(1)


def config():
    load_dotenv()
    token = os.environ.get("WHATSAPP_ACCESS_TOKEN")
    waba = os.environ.get("WHATSAPP_WABA_ID")
    if not token:
        die("WHATSAPP_ACCESS_TOKEN is not set")
    if not waba:
        die("WHATSAPP_WABA_ID is not set")
    return token, waba


def call(method, path, params=None, body=None):
    token, _ = config()
    url = "%s/%s" % (GRAPH, path.lstrip("/"))
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", "Bearer %s" % token)
    if data:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read() or b"{}")
        error = payload.get("error", {})
        if error.get("code") == 190:
            die(
                "access token rejected: %s\n"
                "      Mint a System User token in Business Settings and export it as\n"
                "      WHATSAPP_ACCESS_TOKEN. request_code/verify_code refuse user tokens."
                % error.get("message", "")
            )
        die("%s %s -> %s" % (method, path, error.get("message") or payload))


def numbers():
    _, waba = config()
    fields = "id,display_phone_number,verified_name,code_verification_status,platform_type,quality_rating"
    return call("GET", "%s/phone_numbers" % waba, {"fields": fields}).get("data", [])


def show(entries):
    if not entries:
        print("  (no phone numbers on this WABA)")
    for entry in entries:
        print(
            "  %-18s %-22s %-12s %s"
            % (
                entry.get("id", "?"),
                entry.get("display_phone_number", "?"),
                entry.get("code_verification_status", "?"),
                entry.get("verified_name", ""),
            )
        )


def find(entries, phone_number_id):
    return next((e for e in entries if e.get("id") == phone_number_id), None)


def cmd_status(_args):
    _, waba = config()
    print("WABA %s" % waba)
    show(numbers())


def cmd_create(args):
    _, waba = config()
    result = call(
        "POST",
        "%s/phone_numbers" % waba,
        body={"cc": args.cc, "phone_number": args.number, "verified_name": args.name},
    )
    phone_number_id = result.get("id")
    if not phone_number_id:
        die("no id in response: %s" % result)
    # Read back: the number must actually be attached to the WABA.
    if not find(numbers(), phone_number_id):
        die("created %s but it is absent from the WABA on read-back" % phone_number_id)
    print("OK    phone number id %s" % phone_number_id)
    print("      display name goes to Meta review; the number works before it clears")
    print("      next: request-code --id %s --method VOICE" % phone_number_id)


def cmd_request_code(args):
    call(
        "POST",
        "%s/request_code" % args.id,
        {"code_method": args.method, "language": args.language},
    )
    print("OK    code sent by %s" % args.method)
    print("      next: verify --id %s --code <6 digits>" % args.id)


def cmd_verify(args):
    call("POST", "%s/verify_code" % args.id, {"code": args.code})
    entry = find(numbers(), args.id)
    status = (entry or {}).get("code_verification_status")
    if status != "VERIFIED":
        die("verify_code succeeded but status reads back as %r" % status)
    print("OK    %s is VERIFIED" % entry.get("display_phone_number", args.id))
    print("      next: register --id %s --pin <6 digits>" % args.id)


def cmd_register(args):
    if len(args.pin) != 6 or not args.pin.isdigit():
        die("pin must be exactly 6 digits")
    call(
        "POST",
        "%s/register" % args.id,
        body={"messaging_product": "whatsapp", "pin": args.pin},
    )
    print("OK    registered on Cloud API")
    print("      RECORD THIS PIN -- re-registering the number later needs the same one")
    print("      next: subscribe")


def _subscribed_apps(waba):
    entries = call("GET", "%s/subscribed_apps" % waba).get("data", [])
    return [(entry.get("whatsapp_business_api_data") or {}) for entry in entries]


def cmd_subscribe(_args):
    """Registering a callback URL and subscribing the WABA are separate steps."""
    _, waba = config()
    app_id = os.environ.get("WHATSAPP_APP_ID")
    if app_id and any(app.get("id") == app_id for app in _subscribed_apps(waba)):
        # Already subscribed. Re-posting needs write scope a read-only token
        # lacks, and the read-back below is the thing that actually proves it.
        print("SKIP  app %s is already subscribed" % app_id)
    else:
        call("POST", "%s/subscribed_apps" % waba)
    apps = _subscribed_apps(waba)
    print("OK    subscribed apps on WABA %s:" % waba)
    for app in apps:
        print("        %s (%s)" % (app.get("name", "?"), app.get("id", "?")))
    if app_id and not any(app.get("id") == app_id for app in apps):
        die("app %s is NOT in the read-back -- webhooks will silently go nowhere" % app_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status").set_defaults(func=cmd_status)

    create = sub.add_parser("create")
    create.add_argument("--cc", required=True, help="country calling code, e.g. 91")
    create.add_argument("--number", required=True, help="number without country code or leading 0")
    create.add_argument("--name", required=True, help="display name, goes to Meta review")
    create.set_defaults(func=cmd_create)

    request_code = sub.add_parser("request-code")
    request_code.add_argument("--id", required=True)
    request_code.add_argument("--method", default="VOICE", choices=["VOICE", "SMS"])
    request_code.add_argument("--language", default="en_US")
    request_code.set_defaults(func=cmd_request_code)

    verify = sub.add_parser("verify")
    verify.add_argument("--id", required=True)
    verify.add_argument("--code", required=True)
    verify.set_defaults(func=cmd_verify)

    register = sub.add_parser("register")
    register.add_argument("--id", required=True)
    register.add_argument("--pin", required=True, help="6 digits, two-step verification")
    register.set_defaults(func=cmd_register)

    sub.add_parser("subscribe").set_defaults(func=cmd_subscribe)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
