- **The work board shows each review verdict under the commit its own reviewer named (#415).** When a review
  request named no commit and went to two reviewers, a HOLD that named no commit was shown under the commit the
  other reviewer named, as if it had been about that commit, and the card listed that reviewer as a reviewer of it.
  The HOLD now stands under "no commit named" (`null` in the `/api/work-board` data). It still blocks the work item
  as before, and the work item's candidate commit still comes from the finished answers.
