- **The commands that agenttalk prints for an answer can be copied as they stand (#1335).** When a request number
  could mean more than one question, agenttalk prints one command per question. When different agents asked, the name
  of each stands on its own line above the command. So a copied line holds only the command; add your answer to it.
  The dashboard shows the same text. When an agent's own program had given the refused answer a number for its try
  (`--operation-nonce`), each printed command carries that number too, so the answer counts for that try and the
  agent is not asked to answer again. Nothing to do.
