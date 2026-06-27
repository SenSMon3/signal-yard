"""Delivery schedule for the bundled example."""

ATTEMPTS = 3  # Webhooks get three attempts, including the first delivery.


def delays() -> list[int]:
    return [0] + [2**retry for retry in range(1, ATTEMPTS)]
