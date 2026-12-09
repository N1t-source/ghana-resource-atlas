"""Prepare and score the Ghana suitability model entirely offline."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import rasterio as rio
import yaml


def parse_arguments():
    script = Path(__file__).resolve()
    pipeline = next(parent for parent in script.parents if parent.name == 'pipeline')
    staged = script.parent != pipeline
    if not staged:
        sys.path.insert(0, str(pipeline / 'A5'))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step', choices=['prepare', 'score'])
    parser.add_argument('--raw', type=Path, default=pipeline / 'raw')
    parser.add_argument('--source-catalogue', type=Path, default=pipeline / 'sources.yaml')
    parser.add_argument('--config', type=Path, default=script.with_name('suitability.yaml'))
    parser.add_argument('--work', type=Path, default=pipeline / 'A5' / '.work' / 'model')
    parser.add_argument('--slope', type=Path, default=pipeline / 'derived' / 'slope_deg.tif')
    parser.add_argument('--prepare-only', choices=('osm', 'natural'))
    return parser.parse_args()


def main():
    args = parse_arguments()
    raw_config = args.config.read_bytes()
    config = yaml.safe_load(raw_config)
    config_sha = sha256(raw_config).hexdigest()
    raw_catalogue = args.source_catalogue.read_bytes()
    catalogue_sha = sha256(raw_catalogue).hexdigest()
    catalogue = yaml.safe_load(raw_catalogue)
    evidence_path = args.work / 'prepared.json'
    with rio.Env(GDAL_CACHEMAX=96_000_000, GDAL_NUM_THREADS='2'):
        if args.step == 'prepare':
            from prepare import prepare
            from spatial import Grid

            evidence_path.unlink(missing_ok=True)
            preparation_recipe = b''.join(Path(function.__code__.co_filename).read_bytes()
                                            for function in (prepare, Grid.from_bounds))
            recipe_digest = sha256(preparation_recipe).hexdigest()
            evidence = prepare(args.raw.resolve(), catalogue, config, args.work.resolve(),
                               recipe_digest, only=args.prepare_only)
            if args.prepare_only:
                return
            evidence.update(config_sha256=config_sha, catalogue_sha256=catalogue_sha)
            evidence_path.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
            print(evidence_path, flush=True)
            return
        if not args.slope.is_file():
            raise ValueError('Provide the validated slope raster from A3 with --slope')
        evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
        if evidence['config_sha256'] != config_sha or evidence['catalogue_sha256'] != catalogue_sha:
            raise ValueError('The scoring configuration or source pins changed. Prepare the model inputs again.')
        from score import score

        score(args.work, args.slope, config, catalogue, args.raw.resolve(), evidence)


if __name__ == '__main__':
    main()
