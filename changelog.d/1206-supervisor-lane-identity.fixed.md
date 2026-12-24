- **The supervisor no longer prepares a temporary reviewer in another lane's folder (#1206).** When a lane record
  names a lane inside, that name must match the name it is saved under; if they differ, the record may be a copy of
  another lane's record and point at that lane's folder. The supervisor still accepts older records without a lane
  name. Lane commands refuse mismatched records, and now
  the supervisor does too: its list of lane folders leaves the record out and says why once, and a queued temporary
  reviewer for that lane is refused before the reviewer is added, sent its review request or started. The request is
  closed as denied with the reason recorded, like every other refused lane launch, and the record is not changed.
  Before, the seat's own start caught the mismatch, but only after the reviewer had been added and sent its request.
