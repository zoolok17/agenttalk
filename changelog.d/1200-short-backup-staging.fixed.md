- **A backup into a deep folder no longer fails while the finished backup would have fit (#1200).** A backup is
  first built in a temporary folder next to the finished one, and only renamed to its final name once it has been
  checked. The temporary folder's name was 17 characters longer than the final name. Windows systems that enforce
  short paths refuse a path longer than about 260 characters, so there a backup whose finished files would just fit
  failed halfway while it was being copied. On such a system, before this, with a store whose longest inner path is
  43 characters, a backup failed once the backup folder's path was longer than 112 characters. Now, it works up to
  129 characters, exactly as far as the finished backup can go.
  The short test file that checks whether a backup can use hard links (a second name for the same file, which saves
  space) was 48 characters long. A backup folder that was too deep for that test made the backup copy every file
  without saying so. Its name is now short too, so on such a folder backups keep using hard links. The length of
  the store's own folder never counted: the backup folder is named after a fixed-length code made from it.
  When two backups of the same store start in the same thousandth of a second, the second one cannot take the
  first one's name. Before this, it got 9 more characters added to its name, so a backup that only just fit could be
  finished with files too long to open. Now, it is named after the next thousandth of a second that is still free, a
  name just as long, so it fits wherever the first one fits; its saved list of files keeps the real time. When a
  third backup takes that name just before it, it moves on to the next free one too, so all of them finish and no
  earlier backup is touched. Nothing to do. Technical details: `recovery._make_staging_dir` names the staging folder
  `.tmp-` plus random hex, cut to the length of the timestamp name (20 characters, 56 random bits), and draws again
  up to 5 times if that name is taken; `recovery._publish_backup` renames the checked backup to its timestamp name or
  the next free millisecond, also when another backup takes a name between the look and the rename, up to 1000 of
  them, and refuses the backup after that; the hard-link probe is now `.link-probe`; the fence checks are unchanged.
