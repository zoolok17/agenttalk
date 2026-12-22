- **A backup into a deep folder no longer fails while the finished backup would have fit (#1200).** A backup is
  first built in a temporary folder next to the finished one, and only renamed to its final name once it has been
  checked. The temporary folder's name was 17 characters longer than the final name. Windows refuses a path longer
  than about 260 characters, so a backup whose finished files would just fit failed halfway while it was being copied.
  Before this, with a store whose longest inner path is 43 characters, a backup failed once the backup folder's path
  was longer than 112 characters. Now, it works up to 129 characters, exactly as far as the finished backup can go.
  The short test file that checks whether a backup can use hard links (a second name for the same file, which saves
  space) was 47 characters long. A backup folder that was too deep for that test made the backup copy every file
  without saying so. Its name is now short too, so on such a folder backups keep using hard links. The length of
  the store's own folder never counted: the backup folder is named after a fixed-length code made from it.
  When two backups of the same store start in the same thousandth of a second, the second one cannot take the
  first one's name. Before this, it got 9 more characters added to its name, so a backup that only just fit could be
  finished with files too long to open. Now, it is named after the next thousandth of a second that is still free, a
  name just as long, so it fits wherever the first one fits; its saved list of files keeps the real time. Nothing to
  do. Technical details: `recovery._make_staging_dir` names the staging folder `.tmp-` plus random hex, cut to the
  length of the timestamp name (20 characters, 56 random bits), and draws again up to 5 times if that name is taken;
  `recovery._free_final_dir` picks the next free millisecond for a taken final name, up to 1000 of them, and refuses
  the backup after that; the hard-link probe is now `.link-probe`; the rename into place and the fence checks are
  unchanged.
