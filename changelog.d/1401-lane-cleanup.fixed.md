- **Folders of lanes whose clean-up did not finish are now kept (#1401).** When `lane deliver` or `lane abandon` could
  not remove a lane's folder, or a removal started and its end was never saved, `agenttalk janitor` leaves that folder,
  what is in it and the folders around it alone. `agenttalk lane status` shows these lanes and the next step.
