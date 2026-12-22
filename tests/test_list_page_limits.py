"""Page numbers and sizes out of range answer like the nearest valid ones."""
import pytest

from tests.test_access_paths import people, rec  # noqa: F401
from tests.test_sharing_boundaries import call


@pytest.mark.parametrize("query", ["", "&q=a"])
def test_a_page_out_of_range_is_the_first_page(people, rec, query):  # noqa: F811
    first = call(people, "owner", "get", f"/api/recordings?page=1&per_page=1{query}")
    assert first[0] == 200 and first[1]["pagination"]["total"] >= 1 and len(first[1]["recordings"]) == 1
    for page, size in ((0, 1), (-1, 1), (1, 0), (1, -5)):
        assert call(people, "owner", "get", f"/api/recordings?page={page}&per_page={size}{query}") == first
