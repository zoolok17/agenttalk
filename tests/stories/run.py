"""Play invented team stories against the code in this repository. Run it before a release.

    python tests/stories/run.py --area answers|skipped|reset [--stories 1-400]

Exit code 1: agenttalk and the story's own record differ; 3: no difference, but a step was never tried or is no
longer offered, so the run says nothing about it; 130: stopped with Ctrl+C; 0: none of these.
"""

import sys

from area_answers import Answers, Skipped
from area_reset import Reset
from story_common import main

if __name__ == "__main__":
    sys.exit(main({"answers": Answers, "reset": Reset, "skipped": Skipped}))
