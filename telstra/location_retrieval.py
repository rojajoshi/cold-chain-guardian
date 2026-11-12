"""Location Retrieval API (Beta, CAMARA 0.5.0).

POST /location-retrieval/retrieve with {"device": {"phoneNumber": "+61..."}}
Sandbox always returns a circle at Melbourne CBD (800 m) for normal numbers.
"""


def retrieve(phone: str) -> dict:
    raise NotImplementedError
