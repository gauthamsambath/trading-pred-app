"""Black-76 option prices and implied volatility, on whole arrays."""

import numpy as np
from scipy.special import ndtr

CALL, PUT = 0, 1


def _d1(forward, strike, years, vol):
    spread = vol * np.sqrt(years)
    return (np.log(forward / strike) + 0.5 * spread**2) / spread, spread


def price(side, forward, strike, years, vol):
    d1, spread = _d1(forward, strike, years, vol)
    call = forward * ndtr(d1) - strike * ndtr(d1 - spread)
    return np.where(np.asarray(side) == CALL, call, call - forward + strike)


def delta(side, forward, strike, years, vol):
    d1, _ = _d1(forward, strike, years, vol)
    return np.where(np.asarray(side) == CALL, ndtr(d1), ndtr(d1) - 1)


def theta_per_hour(forward, strike, years, vol):
    """Premium points lost to one hour of clock time."""
    d1, _ = _d1(forward, strike, years, vol)
    density = np.exp(-0.5 * d1**2) / np.sqrt(2 * np.pi)
    return forward * density * vol / (2 * np.sqrt(years)) / (365 * 24)


def implied_vol(side, premium, forward, strike, years):
    """NaN where the premium is below what the option is worth at expiry."""
    premium, forward, strike, years = np.broadcast_arrays(premium, forward, strike, years)
    low, high = np.full(premium.shape, 0.01), np.full(premium.shape, 3.0)
    for _ in range(30):
        middle = (low + high) / 2
        above = price(side, forward, strike, years, middle) > premium
        high = np.where(above, middle, high)
        low = np.where(above, low, middle)
    middle = (low + high) / 2
    bad = ~np.isfinite(premium) | ~np.isfinite(forward) | (middle < 0.0101) | (middle > 2.99)
    return np.where(bad, np.nan, middle)
