"""Play invented team stories against the code in this repository. Run it before a release.

    python tests/stories/run.py --area reset|answers [--stories 1-400]

Exit code 1: agenttalk and the story's own record differ; 3: no difference, but a step that was offered was
never tried, so the run says nothing about it; 0: neither.
"""

import sys

from area_answers import Answers
from area_reset import Reset
from story_common import main

if __name__ == "__main__":
    sys.exit(main({"answers": Answers, "reset": Reset}))
