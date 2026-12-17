"""The few Twilio REST calls JARVIS needs, with httpx (no Twilio SDK), and the webhook signature check.

Keys: Account SID (AC...) and Auth Token from the Twilio Console, and the number bought there.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Any

import httpx

API = "https://api.twilio.com/2010-04-01"
TIMEOUT = 20


class TwilioError(Exception):
    pass


def signature(auth_token: str, url: str, form: dict[str, str]) -> str:
    """What Twilio puts in X-Twilio-Signature: HMAC-SHA1 of the URL plus every POST field, sorted by name."""
    data = url + "".join(k + str(form[k]) for k in sorted(form))
    mac = hmac.new(auth_token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(mac).decode("ascii")


def valid(auth_token: str, url: str, form: dict[str, str], given: str) -> bool:
    return bool(auth_token and given) and hmac.compare_digest(signature(auth_token, url, form), given)


def _say(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def stream_twiml(ws_url: str, token: str) -> str:
    """Connect the call's audio to JARVIS's WebSocket. The token is how JARVIS knows which call it is."""
    return ("<Response><Connect><Stream url=\"" + _say(ws_url) + "\"><Parameter name=\"token\" value=\""
            + _say(token) + "\"/></Stream></Connect></Response>")


def reject_twiml() -> str:
    return "<Response><Reject reason=\"busy\"/></Response>"


class Client:
    def __init__(self, account_sid: str, auth_token: str, http: httpx.Client | None = None):
        self.sid, self.token = account_sid.strip(), auth_token.strip()
        self.http = http or httpx.Client(timeout=TIMEOUT)

    def _req(self, method: str, path: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{API}/Accounts/{self.sid}{path}"
        try:
            r = self.http.request(method, url, data=data, auth=(self.sid, self.token))
        except httpx.HTTPError as e:
            raise TwilioError(f"Twilio couldn't be reached ({type(e).__name__}).") from e
        if r.status_code == 401:
            raise TwilioError("Twilio refused the Account SID and Auth Token. Copy both again from the Twilio Console.")
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400:
            msg = body.get("message") or r.text[:200]
            raise TwilioError(f"Twilio said: {msg} (code {body.get('code', r.status_code)}).")
        return body

    def account(self) -> dict[str, Any]:
        """Name, status and type (Trial or Full) of the account."""
        return self._req("GET", ".json")

    def numbers(self) -> list[dict[str, Any]]:
        return self._req("GET", "/IncomingPhoneNumbers.json?PageSize=100").get("incoming_phone_numbers") or []

    def number_sid(self, number: str) -> str:
        for n in self.numbers():
            if n.get("phone_number") == number:
                return n["sid"]
        raise TwilioError(f"{number} isn't a number on this Twilio account. Buy it in the Twilio Console first.")

    def caller_ids(self) -> list[str]:
        """Numbers verified on the account (his own mobile is, from sign-up): calls may come FROM them."""
        rows = self._req("GET", "/OutgoingCallerIds.json?PageSize=100").get("outgoing_caller_ids") or []
        return [r.get("phone_number", "") for r in rows]

    def number_kind(self, number: str) -> str:
        """'twilio' for a number bought on the account (calls out and in), 'verified' for a verified caller
        ID such as his own mobile (calls out only). Raises TwilioError for anything else."""
        if any(n.get("phone_number") == number for n in self.numbers()):
            return "twilio"
        if number in self.caller_ids():
            return "verified"
        raise TwilioError(f"{number} isn't a number on this Twilio account, nor a verified caller ID. Use a number "
                          "you got in Twilio, or your own mobile that Twilio verified when you signed up.")

    def set_voice_url(self, number: str, url: str) -> None:
        """Where Twilio asks what to do with a call to the number. Empty: Twilio's own default."""
        self._req("POST", f"/IncomingPhoneNumbers/{self.number_sid(number)}.json",
                  {"VoiceUrl": url, "VoiceMethod": "POST"})

    def call(self, to: str, from_: str, twiml: str, time_limit: int) -> dict[str, Any]:
        return self._req("POST", "/Calls.json", {"To": to, "From": from_, "Twiml": twiml, "TimeLimit": str(int(time_limit))})

    def hang_up(self, call_sid: str) -> None:
        self._req("POST", f"/Calls/{call_sid}.json", {"Status": "completed"})
