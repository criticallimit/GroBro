import pytest

from grobro.ha.load_first import calculate_power


@pytest.mark.parametrize("soc,limit", [(0,100),(19,100),(20,150),(30,200),
    (40,300),(50,400),(60,500),(70,600),(80,800),(100,800)])
def test_soc_limits(soc, limit):
    assert calculate_power(1000, 0, soc, 0) == limit


@pytest.mark.parametrize("grid,output,soc,pv,only_pv,expected", [
    (100, 200, 80, 0, False, 298),
    (-100, 200, 80, 0, False, 98),
    (-300, 200, 80, 0, False, 0),
    (2, 200, 80, 0, False, None),
    (3, 200, 80, 0, False, None),
    (1000, 0, 30, 250, False, 200),
    (1000, 0, 30, 251, False, 300),
    (1000, 0, 70, 1000, False, 800),
    (1000, 0, 80, 150, True, 130),
    (1000, 50, 80, 10, True, 0),
    (1000, 800, 80, 1000, False, None),
    (1000, 0, None, 1000, False, None),
    (float("nan"), 0, 80, 1000, False, None),
    (1000, 0, 101, 1000, False, None),
    (1000, 0, 80, -1, False, None),
])
def test_control(grid, output, soc, pv, only_pv, expected):
    assert calculate_power(grid, output, soc, pv, only_pv=only_pv) == expected


def test_device_limit():
    assert calculate_power(1000, 0, 100, 1000, maximum=600) == 600
