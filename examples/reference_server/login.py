"""Sign in to the loopback example without opening the hosted CAPTCHA."""
from karoki.subscription_client import SubscriptionClient
from .server import ORIGIN


def login(client):
    challenge = client.start_email_login("local@example.invalid", "local")
    state = client.complete_email_login(challenge["challenge_id"], "000000")
    if not state.get("account_ready") or not client.access()["entitled"]:
        raise RuntimeError("Local sign-in failed")


if __name__ == "__main__":
    login(SubscriptionClient(ORIGIN))
    print(f"Signed in to {ORIGIN}")
