"""Cross-process sync protocol (spec 6.3, 6.4, 6.7, 6.8): state files, status, pending work,
observed state and wake tokens. Nothing here imports the sync core, the pipeline or the
adapters, so a hook-path launcher can import it cheaply."""
