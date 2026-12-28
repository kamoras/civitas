"""The generated state PVI data (app/data/state_pvi.json) and the generator that computes it."""

import importlib.util
import json
import pathlib

import pytest

from app.pipeline.analyze import member_figures


class TestStatePviData:
    """Guards the generated state PVI data (app/data/state_pvi.json) and the
    generator's compute logic. STATE_PVI used to be a hand-typed inline dict;
    it is now COMPUTED from presidential returns by scripts/fetch_state_pvi.py
    and read via _state_pvi(). These tests lock in both the shipped data's
    sanity and the formula, so a bad regeneration (swapped D/R column, wrong
    baseline, sign flip) fails here instead of silently skewing every
    senator's seat expectation."""

    # Cook's published 2025 state PVIs, as the state table of the Wikipedia
    # revision pinned in district_pvi_sources.json prints them. Exact: the
    # generator weights 2024 at 75% and 2020 at 25% as Cook does, and that
    # reproduces all 51 published values. The equal-weight mean it used
    # until 2026-10 put 18 of them a point off (OR, OH, WI and NJ among the
    # anchors here), when this test allowed +/-1.
    COOK_ANCHORS = {
        "WY": 23, "WV": 21, "MA": -14, "CA": -12, "MI": 0, "PA": 1,
        "GA": 1, "TX": 6, "DC": -44, "OR": -8, "OH": 5, "WI": 0, "NJ": -4,
    }

    def test_shipped_json_is_sane(self):
        pvi = member_figures._state_pvi()
        assert len(pvi) == 51  # 50 states + DC
        assert all(-50 <= v <= 50 for v in pvi.values())
        r_lean = sum(1 for v in pvi.values() if v > 0)
        d_lean = sum(1 for v in pvi.values() if v < 0)
        assert 18 <= r_lean <= 32 and 18 <= d_lean <= 32

    def test_shipped_json_matches_cook(self):
        pvi = member_figures._state_pvi()
        for st, expected in self.COOK_ANCHORS.items():
            assert st in pvi, f"{st} missing from state_pvi.json"
            assert pvi[st] == expected, f"{st}: shipped {pvi[st]:+d} vs Cook {expected:+d}"

    @staticmethod
    def _generator():
        script = (
            pathlib.Path(__file__).resolve().parent.parent
            / "scripts" / "fetch_state_pvi.py"
        )
        spec = importlib.util.spec_from_file_location("fetch_state_pvi", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_shipped_json_reproduces_from_its_inputs(self):
        """Every figure is recomputed from the two-party counts the file
        stores beside it (MEDSL's official 2020 and 2024 state returns), so
        a hand edit of a figure, or of a count, fails here."""
        mod = self._generator()
        raw = json.loads(
            (pathlib.Path(__file__).resolve().parent.parent / "app" / "data" / "state_pvi.json").read_text()
        )
        assert set(raw["inputs"]) == set(raw["_window"].split("+"))
        assert mod.compute_pvi(raw["inputs"]) == raw["states"]
        assert "tonmcg" not in raw["_source"]

    def test_generator_compute_pvi_formula(self):
        """The generator's compute_pvi implements Cook's formula: a state
        that ran exactly at the national two-party split is EVEN; running
        more Republican than the nation yields a positive (R) PVI."""
        mod = self._generator()

        # compute_pvi derives the national two-party split by summing the
        # states it is given (no separate "national" key since the 2026-07
        # rewrite), so ZZ is a huge 50/50 anchor state pinning the national
        # D share to ~50%. Two cycles, earlier then later.
        cycles = ("2020", "2024")
        counts = {
            cycle: {"ZZ": {"D": 1_000_000, "R": 1_000_000},
                    "XX": {"D": 50, "R": 50},    # exactly national -> EVEN
                    "YY": {"D": 40, "R": 60}}    # 10pts more R -> R+10
            for cycle in cycles
        }
        out = mod.compute_pvi(counts)
        assert out["XX"] == 0
        assert out["YY"] == 10  # positive = R lean

        # The recent election weighs three times the earlier: 8 points
        # more R in 2024 and none in 2020 is R+6, where a plain mean
        # would say R+4.
        first, last = cycles
        counts[first]["WW"] = {"D": 50, "R": 50}
        counts[last]["WW"] = {"D": 42, "R": 58}
        assert mod.compute_pvi(counts)["WW"] == 6


class TestStatePviSources:
    """fetch_state_pvi finds its sources by rule: an FEC table's party
    columns by their labels, checked against MEDSL's count of the cycle."""

    @staticmethod
    def _workbook(header: list[str], rows: list[list]) -> bytes:
        import io
        import zipfile

        strings: list[str] = []

        def cell(ref, v):
            if isinstance(v, str):
                strings.append(v)
                return f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>'
            return f'<c r="{ref}"><v>{v}</v></c>'

        table = [["STATE", "POPULAR VOTE", "POPULAR VOTE"], ["", *header], *rows]
        xml_rows = "".join(f'<row r="{i}">' + "".join(cell(f"{'ABC'[j]}{i}", v) for j, v in enumerate(r)) + "</row>"
                           for i, r in enumerate(table, 1))
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="r"><sheets><sheet name="Table 1" r:id="rId1"/>'
                                           f'<sheet name="3. Table 2 Electoral &amp; Pop Vote" r:id="rId2"/></sheets></workbook>')
            zf.writestr("xl/_rels/workbook.xml.rels",
                        '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                        '<Relationship Id="rId2" Target="worksheets/sheet3.xml"/></Relationships>')
            zf.writestr("xl/worksheets/sheet3.xml", f"<worksheet {ns}><sheetData>{xml_rows}</sheetData></worksheet>")
            zf.writestr("xl/sharedStrings.xml", f"<sst {ns}>" + "".join(f"<si><t>{s}</t></si>" for s in strings)
                        + "</sst>")
        return buf.getvalue()

    def test_party_columns_are_read_by_their_labels(self, monkeypatch):
        from app.state_names import STATE_NAMES

        mod = TestStatePviData._generator()
        rows = [[st, 60, 40] for st in STATE_NAMES]
        total = ["Total:", 60 * len(rows), 40 * len(rows)]
        # The 2016 table lists the Republican first: read by label, not position.
        counts = mod.fec_counts(self._workbook(["Trump (R)", "Clinton (D)"], rows + [total]))
        assert counts["AL"] == {"D": 40, "R": 60}
        counts = mod.fec_counts(self._workbook(["Biden (D)", "Trunp (R)"], rows + [total]))
        assert counts["AL"] == {"D": 60, "R": 40}
        with pytest.raises(SystemExit):  # states not summing to the table's total
            mod.fec_counts(self._workbook(["Biden (D)", "Trunp (R)"], rows + [["Total:", 1, 1]]))

    def test_a_column_swap_fails_the_cross_check(self):
        mod = TestStatePviData._generator()
        medsl = {"AL": {"D": 40, "R": 60}}
        mod.cross_check({"AL": {"D": 40, "R": 60}}, medsl, 2024)
        with pytest.raises(SystemExit):
            mod.cross_check({"AL": {"D": 60, "R": 40}}, medsl, 2024)
