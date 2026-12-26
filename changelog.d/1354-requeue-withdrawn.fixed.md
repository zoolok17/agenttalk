- **Sending a failed message again no longer brings back work that was called off (#1354, part of #706).** When a lead
  withdraws a request (`agenttalk rescind`) and the agent's turn then fails, `agenttalk dead-letter requeue` now refuses to
  send it again and stores nothing. Before, the withdrawn request became valid again and the agent worked on it.
  - This holds for every kind of request: a task, a review request, a question, a proposal, and a copy of a request sent
    to a group. The refusal says who withdrew the request and when, and shows how to send the work as new work under a new
    request id.
  - The command also refuses when it cannot check, and names the file. When another program holds the file, run the same
    command again once the file can be read. A damaged file may itself be a withdrawal, of this request or of another one:
    `agenttalk prune --invalid --dry-run` lists all damaged files. If one is a withdrawal, leave the files and send work
    that is still wanted as a new request. Only when none is, set them aside with `agenttalk prune --invalid` and run the
    command again.
  - The notice about a failed message suggests `agenttalk dead-letter resolve` for a withdrawn request, with `--from`
    already filled in, and says why. When the withdrawal cannot be read, it says that it could not check.
  - A refusal of a repeated requeue no longer tells you to try an earlier copy that would be refused too. It shows the way
    to send new work instead.
  - One limit stays (#1360): a request to one agent that is already among the failed messages (the dead letters) cannot be
    withdrawn. `agenttalk rescind` still refuses it; when agenttalk can be certain, it also says how to
    close it.
