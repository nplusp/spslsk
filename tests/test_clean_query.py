"""Tests for _clean_query's year stripping.

The year pattern used to be a bare \\d{4}, which ate any four digits:
"0010X0010" became "X" (slskd rejects that search with 400) and
"Buckfunk 3000" lost half its name.
"""
import pytest

from app.downloader import _clean_query


class TestCleanQueryKeepsDigitsInNames:
    @pytest.mark.parametrize("text, expected", [
        ("0010X0010", "0010X0010"),
        ("0010X0010, De Vagebønd", "0010X0010, De Vagebønd"),
        ("Buckfunk 3000", "Buckfunk 3000"),
        ("Little Helper 337-1", "Little Helper 337-1"),
        ("Planet Of Drums 02", "Planet Of Drums 02"),
        ("GBLFT1740065", "GBLFT1740065"),
        ("1998.7.16 Tokyo", "1998.7.16 Tokyo"),
        ("Ad 2019 Neotokyo", "Ad 2019 Neotokyo"),
        ("1999", "1999"),
    ])
    def test_digits_that_are_part_of_a_name_survive(self, text, expected):
        assert _clean_query(text) == expected


class TestCleanQueryStillStripsYearNoise:
    @pytest.mark.parametrize("text, expected", [
        ("Song (2015)", "Song"),
        ("Song - 2011 Remaster", "Song"),
        ("Song - Remastered 2009", "Song"),
        ("Song [Remastered] (1999)", "Song"),
        # Real titles from a user's list where the year sits next to
        # "Remaster" but not at the end of the string.
        ("The Lady in the Moon - 2022 Remastered Version", "The Lady in the Moon - Version"),
        ("Re-Edit) - 2017 - Remaster", "Re-Edit)"),
        ("Bitches from Hell - Remastered 2015 (Original Mix)", "Bitches from Hell - (Original Mix)"),
    ])
    def test_spotify_year_markers_are_removed(self, text, expected):
        assert _clean_query(text) == expected
