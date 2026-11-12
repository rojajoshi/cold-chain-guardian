"""Fleet simulator.

Generates trucks moving along routes (data/routes.json), temperature readings,
and scenario events: tracker goes dark, phone off route, both dark.
Sends notification-shaped "went dark" events in place of Loss of Connectivity
(the sandbox does not send notifications). Also tracks $ saved for the demo.

Driver phone test numbers decide Location Verification results:
  normal number      -> TRUE  (on route)
  +61400002001       -> FALSE (off route)
  +61400002002       -> PARTIAL
  +61400004224       -> 422 UNABLE_TO_LOCATE (unreachable)
"""


def main():
    raise NotImplementedError


if __name__ == "__main__":
    main()
