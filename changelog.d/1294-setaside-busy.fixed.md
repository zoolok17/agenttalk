- **An agent's program no longer ends when it cannot put a failed message aside.** After too many failed
  tries, agenttalk moves a message out of the way so the agent can go on. If the shared store was busy just
  then, or a write failed (the file was in use, the disk was full), the whole program could stop. Now it waits
  and tries again, without spending another model turn. The message stays first in line until it has been put
  aside, and `status` and the program's own error output say what is wrong. A move that was cut off halfway is
  finished at the next try or the next start. If the disk is full, you may get the warning about the failed
  message twice. A disk that is already full when a failed turn is being recorded can still stop the program
  ([#1294](https://github.com/zoolok17/agenttalk/issues/1294)).
