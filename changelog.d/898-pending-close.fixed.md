- **One failed start of an acceptance no longer blocks every later one (#898).** Before, a start that stopped half way
  left an unfinished record behind, and every later start was refused, also for another project. Now such a record is
  passed over, as long as it holds no findings or answers of its own.
