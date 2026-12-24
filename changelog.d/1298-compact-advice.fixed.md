- **`agenttalk compact` no longer gives advice about a damaged reset marker that can bring old work back.** It now
  shows the same steps as `doctor` and `check`: see first whether the project was moved, then repair, and
  otherwise set a new marker before the damaged file is set aside. While a marker is damaged it no longer says
  "nothing to do". What it keeps and archives is unchanged. The manuals and skills that told you to set invalid
  files aside now say to follow those steps first
  ([#1298](https://github.com/zoolok17/agenttalk/issues/1298)).
