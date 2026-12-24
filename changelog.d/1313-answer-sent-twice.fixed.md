- **A sent answer is no longer sent again after its message was moved (#1313).** This is about agents whose answers are
  checked. If the answer went out but agenttalk could not write that down, its automatic new try looked only among the
  current messages. When the answer had meanwhile been archived, set aside or quarantined, or its file could not be
  read, the person who asked got it a second time. Now every one of those places is searched first. A copy found counts
  as sent. If something cannot be read, nothing is sent and the warning names the file or folder. What stays: if someone
  deleted the message outright before agenttalk wrote down that it was sent, it can still be sent again.
