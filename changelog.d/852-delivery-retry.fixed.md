- **A second try of a delivery no longer rejects a valid result (#852).** Before, when a lane (one seat's work area) had
  its folder saved as `{ROOT}/...`, a retry started from another folder read it from the wrong place and set the result
  aside. A first delivery failed the same way. Now the path is read from the team's folder.
