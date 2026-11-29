"""Legacy memo compatibility and bounded transport tests; no real keys or network."""

import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from test_query_server import create_fixtures


@unittest.skipUnless(importlib.util.find_spec("epigenome_lens") and importlib.util.find_spec("numpy"),
                     "backend source and NumPy are required")
class LiveByokTransportTest(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from epigenome_lens import live_byok
        from epigenome_lens.query import QueryEngine

        self.np = np
        self.live = live_byok
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.memo = self.root / "memo"
        fixtures = create_fixtures(np, self.root)
        self.fasta = fixtures["fasta_path"]
        self.preflight = QueryEngine(**fixtures).query_variant(query="chr1:6001 A>C")
        self.variant = self.preflight["variant"]
        self.interval = SimpleNamespace(chromosome="chr1", start=0, end=16_384)
        self.alleles = live_byok._alleles(self.fasta, self.variant, (0, 16_384))

    def write_legacy_memo(self, seq):
        # Identity fields and hashing from the archived ConservativeClient, not the new helper.
        identity = {"sequence_sha256": hashlib.sha256(seq.encode()).hexdigest(),
                    "interval": {"chromosome": "chr1", "start": 0, "end": 16_384},
                    "outputs": ["CHIP_HISTONE", "ATAC"], "model_version": "ALL_FOLDS", "sdk": "2.0.0",
                    "organism": "HOMO_SAPIENS", "api_version": "v2", "condition": "EFO:0002067", "assembly": "hg38"}
        directory = self.memo / "ag2" / hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        directory.mkdir(parents=True)
        tracks = {}
        for name, resolution in (("chip_histone", 128), ("atac", 1)):
            self.np.save(directory / f"{name}.npy", self.np.ones((16_384 // resolution, 1), dtype=self.np.float32), allow_pickle=False)
            (directory / f"{name}.tsv").write_text(
                "name\tbiosample_curie\timputation_mode\thistone_mark\nfixture\tEFO:0002067\tobserved\tH3K27ac\n", encoding="utf-8")
            tracks[name] = {"resolution": resolution, "interval": identity["interval"]}
        summary = {"identity": identity, "tracks": tracks,
                   "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()}}
        (directory / "response.json").write_text(json.dumps(summary), encoding="utf-8")
        return directory, identity

    def test_archived_memo_identity_and_checksum(self):
        self.assertEqual(sum(a != b for a, b in zip(*self.alleles)), 1)
        directory, identity = self.write_legacy_memo(self.alleles[0])
        self.assertEqual(self.live._memo_identity(self.alleles[0], self.interval), identity)

        def read_tsv(path, *, sep):
            with path.open(encoding="utf-8") as stream:
                return list(csv.DictReader(stream, delimiter=sep))

        hit = self.live._read_memo(self.memo, identity, self.interval, read_tsv)
        self.assertEqual(hit["chip_histone"].values.shape, (128, 1))
        self.assertIsNone(self.live._read_memo(self.memo, self.live._memo_identity(self.alleles[1], self.interval),
                                               self.interval, read_tsv))
        with (directory / "atac.tsv").open("a", encoding="utf-8") as stream:
            stream.write("corrupt\n")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.live._read_memo(self.memo, identity, self.interval, read_tsv)

    @unittest.skipUnless(importlib.util.find_spec("alphagenome"), "optional pinned BYOK SDK not installed")
    def test_two_sequence_calls_share_deadline_and_existing_memos_skip_rpcs(self):
        from alphagenome.models.v2 import dna_client, track_data_utils
        from alphagenome.protos.v2 import dna_model_service_pb2_grpc
        import grpc
        import pandas as pd

        names = (dna_client.OutputType.CHIP_HISTONE.to_proto(), dna_client.OutputType.ATAC.to_proto())
        outputs = [SimpleNamespace(output_type=value, track_data=resolution, HasField=lambda _: True)
                   for value, resolution in zip(names, (128, 1))]
        stub = MagicMock()
        stub.PredictSequence.return_value = SimpleNamespace(outputs=outputs)

        def decode(resolution, *, interval):
            return SimpleNamespace(values=self.np.ones((16_384 // resolution, 1), dtype=self.np.float32),
                                   resolution=resolution, interval=interval,
                                   metadata=pd.DataFrame([{"biosample_curie": "EFO:0002067", "imputation_mode": "observed",
                                                           "histone_mark": "H3K27ac", "name": "fixture"}]))

        provider = self.live.make_live_provider(self.fasta, memo_root=self.memo)
        key = "local-fixture-not-a-provider-key"
        with patch.object(grpc, "secure_channel") as channel, patch.object(self.live, "STOP_FILE", self.root / "absent.STOP"), \
                patch.object(dna_model_service_pb2_grpc, "DnaModelServiceV2Stub", return_value=stub), \
                patch.object(track_data_utils, "from_protos", side_effect=decode), \
                patch.object(self.live, "time", SimpleNamespace(monotonic=iter((100.0, 101.0, 102.0)).__next__)):
            result = provider(self.preflight, key)
            calls = stub.PredictSequence.call_args_list
            self.assertEqual([c.args[0].sequence for c in calls], list(self.alleles))
            self.assertEqual([c.kwargs["timeout"] for c in calls], [19.0, 18.0])
            self.assertTrue(all(c.kwargs["metadata"] == (("x-goog-api-key", key),) for c in calls))
            self.assertEqual(channel.return_value.__exit__.call_count, 1)
            self.assertEqual(result["cache"]["api_calls"], 2)
            self.assertNotIn(key, json.dumps(result))
            self.assertIsNone(result["ag1"])
            self.assertIsNone(result["ag2"]["scores"])
            self.assertFalse(self.memo.exists())
        for allele in self.alleles:
            self.write_legacy_memo(allele)
        with patch.object(grpc, "secure_channel", side_effect=AssertionError("memo hit must not open a channel")):
            cached = provider(self.preflight, key)
        self.assertEqual(cached["cache"]["tier"], "byok_memo")
        self.assertEqual(cached["cache"]["api_calls"], 0)
        self.assertIs(cached["cache"]["cache_hit"], True)
