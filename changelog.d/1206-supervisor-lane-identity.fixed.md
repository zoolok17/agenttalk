- **The supervisor no longer prepares a temporary reviewer in another lane's folder (#1206).** A lane record names
  its lane inside, and that name must match the name it is saved under; if they differ, or the name is empty or not
  text, the record may be a copy of another lane's record and point at that lane's folder. Since #834 every lane
  command refuses such a record, and now the supervisor does too: its list of lane folders leaves the record out and
  says why once, and a queued temporary reviewer for that lane is refused before the reviewer is added, sent its
  review request or started. The request is closed as denied with the reason recorded, like every other refused lane
  launch, and the record is not changed. A record from an older version, with no lane name inside at all, still
  starts in the supervisor as before, unless its folder belongs to another lane or its branch names another lane:
  then it is treated as such a copy and refused in the same way. `wrap --lane-id` is unchanged: as in 0.108.0, it
  refuses a record whose lane name is missing or does not match. Before, the seat's own start caught the mismatch,
  but only after the reviewer had been added and sent its request.
