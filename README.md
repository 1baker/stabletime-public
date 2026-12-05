# StableTime clock evidence

A Python reference for estimating a UTC time interval from two independent, already-authenticated time observations and a monotonic counter. It applies drift bounds and refuses stale or contradictory evidence.

This offline export accepts observations supplied by its caller. It does not authenticate observations, make network requests, read or set the system clock, or install a service. The included tests use synthetic observations.

Run the tests with Python 3.10 or newer: `PYTHONPATH=src python3 -m unittest discover -s tests -v`.

[MIT license](LICENSE).
