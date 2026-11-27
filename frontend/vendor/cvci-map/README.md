# Shared CVCI map modules

The generated ESM and TypeScript declarations here come from `cvci-map/src` in CVCI at `5bb1bae7e1cb8346ce217c6c800876437234fab3`. DeerFlow uses the SDK loader, coordinate transformations, and viewport helper. The frontend and Docker builds consume this snapshot directly.

From the DeerFlow frontend, run `node scripts/sync-cvci-map.mjs <CVCI checkout> --check` to verify provenance. Run without `--check` to regenerate the snapshot.
