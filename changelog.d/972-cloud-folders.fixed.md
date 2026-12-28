- **On Windows, agenttalk keeps a lane’s working copy when it cannot safely check a folder inside it (Refs #972).**
  Previously, cleanup could skip a cloud folder and remove a message store inside it. Now cleanup stops when Windows
  marks a folder as special and it is not a link, or says some contents may be missing from this computer.
  Fully local folders that Windows shows as ordinary folders are checked as before.
