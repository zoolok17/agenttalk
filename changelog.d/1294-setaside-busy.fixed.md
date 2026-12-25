- **An agent's program no longer ends when it cannot put a failed message aside.** After too many failed
  tries, agenttalk moves a message out of the way so the agent can go on. If the shared store was busy just
  then, or the message file was in use, the whole program could stop. Now it waits and tries again, without
  spending another model turn. The message stays first in line until it has been put aside, and the
  program's own error output says what is wrong. If a write fails after the message was already moved (a full
  disk), the program still stops; the next start finishes the move, oldest first. Only a move that was cut short
  is finished this way: older set-aside messages are left alone, also after a reset or a restored backup,
  and also an older copy of the very same message that already lies in the folder. If that
  next start cannot finish it, agenttalk names the message and goes on, and tries again at a later start. A disk that is full while a failed turn is being recorded
  can still stop the program
  ([#1294](https://github.com/zoolok17/agenttalk/issues/1294)).
