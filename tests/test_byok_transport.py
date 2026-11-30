"""Legacy memo compatibility and bounded transport tests; no real keys or network."""

from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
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
        self.engine = QueryEngine(**fixtures)
        self.preflight = self.engine.query_variant(query="chr1:6001 A>C")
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
        call = stub.PredictSequence.future.return_value
        call.result.return_value = SimpleNamespace(outputs=outputs)
        call.done.return_value = True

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
                patch.object(self.live, "time", SimpleNamespace(monotonic=iter((100.0, 101.0, 102.0, 200.0, 201.0)).__next__)):
            result = provider(self.preflight, key, disconnected=lambda: False)
            calls = stub.PredictSequence.future.call_args_list
            self.assertEqual([c.args[0].sequence for c in calls], list(self.alleles))
            self.assertEqual([c.kwargs["timeout"] for c in calls], [19.0, 18.0])
            self.assertTrue(all(c.kwargs["metadata"] == (("x-goog-api-key", key),) for c in calls))
            self.assertEqual(channel.return_value.__exit__.call_count, 1)
            self.assertEqual(result["cache"]["api_calls"], 2)
            self.assertNotIn(key, json.dumps(result))
            self.assertIsNone(result["ag1"])
            self.assertIsNone(result["ag2"]["scores"])
            self.assertFalse(self.memo.exists())
            self.write_legacy_memo(self.alleles[0])
            stub.PredictSequence.future.reset_mock()
            partial = provider(self.preflight, key, disconnected=lambda: False)
            self.assertEqual(stub.PredictSequence.future.call_count, 1)
            self.assertEqual(stub.PredictSequence.future.call_args.args[0].sequence, self.alleles[1])
            self.assertEqual(partial["cache"]["api_calls"], 1)
            self.assertEqual(partial["cache"]["rpc"]["cache_hits"], 1)
        self.write_legacy_memo(self.alleles[1])
        with patch.object(grpc, "secure_channel", side_effect=AssertionError("memo hit must not open a channel")):
            cached = provider(self.preflight, key, disconnected=lambda: False)
        self.assertEqual(cached["cache"]["tier"], "byok_memo")
        self.assertEqual(cached["cache"]["api_calls"], 0)
        self.assertIs(cached["cache"]["cache_hit"], True)

    @unittest.skipUnless(importlib.util.find_spec("alphagenome"), "optional pinned BYOK SDK not installed")
    def test_each_preset_carries_its_condition_and_returns_only_matching_observed_tracks(self):
        from alphagenome.models.v2 import dna_client, model_condition, track_data_utils
        from alphagenome.protos.v2 import dna_model_service_pb2_grpc
        import grpc
        import pandas as pd

        # The browser menu must not offer a preset the server does not recognize.
        import re
        page = Path(__file__).resolve().parents[1] / 'web/index.html'
        if page.is_file():
            self.assertEqual(tuple(re.findall(r'<option value="(EFO:[0-9]+)"', page.read_text())),
                             self.live.PRESET_CONDITIONS)
        names = (dna_client.OutputType.CHIP_HISTONE.to_proto(), dna_client.OutputType.ATAC.to_proto())
        outputs = [SimpleNamespace(output_type=name, track_data=res, HasField=lambda _: True)
                   for name, res in zip(names, (128, 1))]
        stub = MagicMock()
        stub.PredictSequence.future.return_value.result.return_value = SimpleNamespace(outputs=outputs)
        stub.PredictSequence.future.return_value.done.return_value = True

        def decode(resolution, *, interval):
            # The extra columns must not appear, even when they look like a green signal.
            modes = [(condition, 'observed'), (condition, 'imputed_supported'), ('EFO:0000000', 'observed')]
            if condition == 'EFO:0001187' and resolution == 1:
                modes = modes[1:]  # Supports partial coverage, not imputed fallback.
            rows = [{"biosample_curie": curie, "imputation_mode": mode, "histone_mark": "H3K27ac", "name": str(i)}
                    for i, (curie, mode) in enumerate(modes)]
            return SimpleNamespace(values=self.np.ones((16_384 // resolution, len(rows)), dtype=self.np.float32),
                                   resolution=resolution, interval=interval, metadata=pd.DataFrame(rows))

        with patch.object(grpc, 'secure_channel'), patch.object(self.live, 'STOP_FILE', self.root/'absent.STOP'), \
                patch.object(dna_model_service_pb2_grpc, 'DnaModelServiceV2Stub', return_value=stub), \
                patch.object(track_data_utils, 'from_protos', side_effect=decode):
            provider = self.live.make_live_provider(self.fasta)
            for condition in self.live.PRESET_CONDITIONS:
                with self.subTest(condition=condition):
                    stub.PredictSequence.future.reset_mock()
                    stub.PredictSequence.future.return_value.result.return_value = SimpleNamespace(
                        outputs=outputs[1:] if condition == 'EFO:0001203' else outputs)
                    preview = self.engine.query_variant(query='chr1:6001 A>C', condition=condition)
                    result = provider(preview,'local-fixture-only',disconnected=lambda:False)
                    expected = model_condition.from_curies([condition]).to_proto()
                    calls = stub.PredictSequence.future.call_args_list
                    self.assertEqual(len(calls),2)
                    self.assertTrue(all(c.args[0].condition == expected for c in calls))
                    self.assertEqual(result['cache']['api_calls'],2)
                    self.assertEqual(result['condition']['curie'],condition)
                    self.assertFalse(result['condition']['mlp_applicable'])
                    self.assertIsNone(result['ag1'])
                    bundle=result['ag2']['tracks_bundle']
                    self.assertEqual(bundle['provenance']['condition'],condition)
                    self.assertEqual(len(bundle['tracks']), 1 if condition in ('EFO:0001187', 'EFO:0001203') else 2)
                    self.assertTrue(all(t['imputation_mode']=='observed' for t in bundle['tracks']))
            condition = 'EFO:0001187'
            stub.PredictSequence.future.return_value.result.return_value = SimpleNamespace(outputs=[])
            preview = self.engine.query_variant(query='chr1:6001 A>C', condition=condition)
            with self.assertRaises(self.live.ByokNoObservedTracks):
                provider(preview, 'local-fixture-only', disconnected=lambda:False)

    @unittest.skipUnless(importlib.util.find_spec("alphagenome"), "optional pinned BYOK SDK not installed")
    def test_loopback_grpc_protobuf_and_rpc_cancellation(self):
        import grpc
        import pandas as pd
        from alphagenome.data import genome, track_data
        from alphagenome.models.v2 import dna_client, track_data_utils
        from alphagenome.protos.v2 import dna_model_service_pb2, dna_model_service_pb2_grpc

        test = self
        started, cancelled, stall = (threading.Event() for _ in range(3))
        key = "local-fixture-not-a-provider-key"
        received = []
        interval = genome.Interval("chr1", 0, 16_384)
        response = dna_model_service_pb2.PredictSequenceResponse()
        for output, resolution in ((dna_client.OutputType.CHIP_HISTONE, 128), (dna_client.OutputType.ATAC, 1)):
            track = track_data.TrackData(self.np.ones((16_384 // resolution, 1), dtype=self.np.float32),
                                         pd.DataFrame([{"name": "fixture", "strand": ".", "biosample_curie": "EFO:0002067",
                                                        "imputation_mode": "observed", "histone_mark": "H3K27ac"}]),
                                         resolution=resolution, interval=interval)
            response.outputs.add(output_type=output.to_proto(), track_data=track_data_utils.to_protos(track))

        class FakeUpstream(dna_model_service_pb2_grpc.DnaModelServiceV2Servicer):
            def PredictSequence(self, request, context):
                test.assertEqual(dict(context.invocation_metadata()).get("x-goog-api-key"), key)
                received.append(hashlib.sha256(request.sequence.encode()).hexdigest())
                if stall.is_set():
                    context.add_callback(cancelled.set)
                    started.set()
                    cancelled.wait(3)
                return response

        pool = self.enterContext(ThreadPoolExecutor(max_workers=2))
        server = grpc.server(pool)
        dna_model_service_pb2_grpc.add_DnaModelServiceV2Servicer_to_server(FakeUpstream(), server)
        port = server.add_insecure_port("127.0.0.1:0")
        self.assertGreater(port, 0)
        server.start()
        self.addCleanup(lambda: server.stop(0).wait(timeout=3))
        provider = self.live.make_live_provider(self.fasta)

        # Redirect the transport locally; this checks real protobuf/RPC behavior,
        # not Google's endpoint, TLS or quota. The container has no external network.
        with patch.object(grpc, "secure_channel", side_effect=lambda *_args, **_kw: grpc.insecure_channel(f"127.0.0.1:{port}")), \
                patch.object(self.live, "STOP_FILE", self.root / "absent.STOP"):
            payload = provider(self.preflight, key, disconnected=lambda: False)
            self.assertEqual(received, [hashlib.sha256(s.encode()).hexdigest() for s in self.alleles])
            self.assertEqual({t["kind"] for t in payload["ag2"]["tracks_bundle"]["tracks"]}, {"histone", "atac"})
            stall.set()
            with self.assertRaises(self.live.ByokClientDisconnected):
                provider(self.preflight, key, disconnected=started.is_set)
            self.assertTrue(cancelled.wait(1), "gRPC server did not receive cancellation")
            self.assertEqual(len(received), 3, "no ALT call may start after REF is aborted")

    def test_memo_refuses_symlinks_and_alleles_normalizes_ambiguous_bases(self):
        directory, identity = self.write_legacy_memo(self.alleles[0])
        outside = self.root / "outside.tsv"
        outside.write_text("name\n", encoding="utf-8")
        (directory / "atac.tsv").unlink()
        (directory / "atac.tsv").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.live._read_memo(self.memo, identity, self.interval, lambda *a, **k: [])

        # Non-ACGT IUPAC bases normalize to N while preserving REF/ALT substitution
        fasta = self.root / "ambig.fa"
        seq = "R" * 100 + "A" + "y" * (16_384 - 101)
        fasta.write_bytes((">chr1\n" + seq + "\n").encode("ascii"))
        fasta.with_suffix(".fa.fai").write_text(f"chr1\t{len(seq)}\t6\t{len(seq)}\t{len(seq) + 1}\n", encoding="utf-8")
        ref_seq, alt_seq = self.live._alleles(fasta, {"chrom": "chr1", "pos": 101, "ref": "A", "alt": "G"}, (0, 16_384))
        self.assertEqual(ref_seq[0], "N")
        self.assertEqual(ref_seq[100], "A")
        self.assertEqual(alt_seq[100], "G")
        self.assertEqual(ref_seq[-1], "N")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.live._alleles(fasta, {"chrom": "chr1", "pos": 101, "ref": "C", "alt": "G"}, (0, 16_384))

    @unittest.skipUnless(importlib.util.find_spec("alphagenome"), "optional pinned BYOK SDK not installed")
    def test_stop_file_and_grpc_error_status_mapping(self):
        import grpc
        from alphagenome.protos.v2 import dna_model_service_pb2_grpc

        provider = self.live.make_live_provider(self.fasta)
        stop = self.root / "alphagenome-v2.STOP"
        stop.touch()
        stub = MagicMock()
        with patch.object(grpc, "secure_channel"), patch.object(self.live, "STOP_FILE", stop), \
                patch.object(dna_model_service_pb2_grpc, "DnaModelServiceV2Stub", return_value=stub):
            with self.assertRaises(self.live.ByokBusy):
                provider(self.preflight, "local-fixture-key", disconnected=lambda: False)
            self.assertEqual(stub.PredictSequence.future.call_count, 0)

        stop.unlink()
        for code, expected_exc in (
            (grpc.StatusCode.UNAUTHENTICATED, self.live.ByokKeyRejected),
            (grpc.StatusCode.PERMISSION_DENIED, self.live.ByokKeyRejected),
            (grpc.StatusCode.DEADLINE_EXCEEDED, TimeoutError),
            (grpc.StatusCode.RESOURCE_EXHAUSTED, self.live.ByokBusy),
            (grpc.StatusCode.INTERNAL, RuntimeError),
        ):
            class FakeRpcError(grpc.RpcError):
                def __init__(self, status_code):
                    self._code = status_code

                def code(self):
                    return self._code

            stub.PredictSequence.future.reset_mock()
            stub.PredictSequence.future.return_value.result.side_effect = FakeRpcError(code)
            stub.PredictSequence.future.return_value.done.return_value = True
            with self.subTest(code=code.name), patch.object(grpc, "secure_channel"), \
                    patch.object(self.live, "STOP_FILE", stop), \
                    patch.object(dna_model_service_pb2_grpc, "DnaModelServiceV2Stub", return_value=stub):
                with self.assertRaises(expected_exc):
                    provider(self.preflight, "local-fixture-key", disconnected=lambda: False)
