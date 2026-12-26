- **Janitor now also keeps a checkout when its lane's publication mark is empty or damaged (#428).** Before, it could take
  such a lane for a finished one. A missing mark or an explicit false still allows finished lanes to be cleaned up.
  Lane GC now asks you to run `lane status`, then `lane recover`, then `lane deliver` or `lane abandon` (#894).
