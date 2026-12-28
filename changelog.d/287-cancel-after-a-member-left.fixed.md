- **A cancelled group request now reaches everybody who is still in the team (#287, part).** Before, `rescind` stopped
  at the first member who had left. Members after that one were never told, although the request already showed as
  withdrawn. Now the command goes on, names those who have left, and ends with success if nobody else was missed. If
  nobody can be told, it fails as before. A request to one person who has left, and a request that was handed on to
  someone else, behave as before.
