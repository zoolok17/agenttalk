- **Invalid epoch barriers stop action checks:** `check --epoch` now names a barrier that cannot be validated and asks you to repair it or create a replacement before removing it. (#1156)
If signing is switched on later, an older unsigned barrier stops epoch checks until a new barrier is bumped and the invalid one is pruned.
