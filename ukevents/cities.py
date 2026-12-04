"""UK places to search on Meetup, each with a 25-mile radius.

Chosen to cover the UK's population centres with overlapping 25-mile circles; overlap
is fine because events are de-duplicated by id. Ordered by size, so `--cities 10`
gives the ten biggest.
"""
UK_CITIES = [
    "london", "birmingham", "manchester", "glasgow", "leeds", "liverpool", "newcastle-upon-tyne",
    "sheffield", "bristol", "edinburgh", "cardiff", "belfast", "nottingham", "leicester",
    "southampton", "brighton", "coventry", "plymouth", "reading", "cambridge", "oxford",
    "aberdeen", "dundee", "exeter", "norwich", "york", "hull", "swansea", "milton-keynes",
    "bournemouth", "stoke-on-trent", "derby", "inverness", "lancaster", "ipswich",
    "canterbury", "gloucester", "carlisle", "lincoln", "middlesbrough",
]
