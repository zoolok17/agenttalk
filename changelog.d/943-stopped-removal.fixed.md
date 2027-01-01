- **A removal that stopped half way is no longer reported as "kept" (#943).** Before, the cleanup command could say a
  folder was kept and not checked, although part of it was already deleted. Now it says the removal started and stopped.
  A removal that completed stays reported as removed, even when releasing its lock failed afterwards.
