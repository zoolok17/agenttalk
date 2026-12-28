- **A damaged stored review requirement now gives a plain refusal (#888).** Before, the command ended in an internal
  error or reported missing evidence. Now it names the damaged entry, says to
  restore that record from a backup first, and warns what is lost if you move it aside instead. The damaged record is not
  changed. A new attempt that was refused can leave an unfinished record that keeps its number: after restoring the
  original, try again under a new number.
