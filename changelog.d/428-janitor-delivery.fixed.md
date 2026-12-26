- **Janitor now keeps a checkout while its lane's delivery is unfinished or its publication mark is damaged (#428).**
  A missing mark or an explicit false still allows finished lanes to be cleaned up. Lane GC now points to lane status
  instead of suggesting delivery or recovery commands that may be refused (#894).
