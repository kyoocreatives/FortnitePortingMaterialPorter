"""UE's SkyAtmosphere, in numpy - the model behind the sky-view LUTs.

Hillaire 2020 ("A Scalable and Production Ready Sky and Atmosphere Rendering
Technique"), which is what UE's SkyAtmosphere implements:

    1. transmittance LUT     optical depth to the top of the atmosphere, per
                             altitude and zenith cosine (planet shadow -> 0)
    2. multi-scattering LUT  Psi_ms per altitude and sun zenith cosine: second
                             order light from 64 directions over the sphere,
                             ground bounce included, summed as a geometric
                             series 1 / (1 - f_ms)
    3. sky view              32 steps along each view ray: Rayleigh + Mie
                             (Henyey-Greenstein) single scattering towards the
                             sun, plus sigma_s * Psi_ms * MultiScatteringFactor,
                             integrated per segment the energy-conserving way

Units: km, luminance per unit sun illuminance times the sun's colour and
intensity, times SkyLuminanceFactor * SkyAndAerialPerspectiveLuminanceFactor
- what SkyAtmosphereViewLuminance hands the sky material.

Parameters come from tod.atmosphere_params(data, hour): the day sequences' keys
over the day-sequence actor's component values over UE's class defaults.
(From fpv4_clouds/tools/sky_model.py.)
"""
import numpy as np

PI = np.pi


class Atmosphere:
    def __init__(self, p):
        self.p = p
        self.Rg = p["ground_radius"]
        self.Rt = p["ground_radius"] + p["height"]
        self.bR = np.asarray(p["rayleigh"], float)
        self.bMs = np.asarray(p["mie_scattering"], float)
        self.bMa = np.asarray(p["mie_absorption"], float)
        self.bO = np.asarray(p["ozone"], float)
        self.HR, self.HM = p["rayleigh_height"], p["mie_height"]
        self.g = p["mie_g"]
        tip, val, width = p["ozone_tent"]
        self.o_l0, self.o_c0 = val / width, val - tip * val / width
        self.o_l1, self.o_c1 = -val / width, val + tip * val / width
        self.o_tip = tip
        self._transmittance_lut()
        self._multiscatter_lut()

    # ------------------------------------------------------------ media
    def densities(self, h):
        rR = np.exp(-np.maximum(h, 0.0) / self.HR)
        rM = np.exp(-np.maximum(h, 0.0) / self.HM)
        lin = np.where(h < self.o_tip, self.o_l0 * h + self.o_c0, self.o_l1 * h + self.o_c1)
        rO = np.clip(lin, 0.0, 1.0)
        return rR, rM, rO

    def media(self, h):
        """scattering Rayleigh, scattering Mie, extinction - each (..., 3)"""
        rR, rM, rO = self.densities(h)
        sR = rR[..., None] * self.bR
        sM = rM[..., None] * self.bMs
        ext = sR + rM[..., None] * (self.bMs + self.bMa) + rO[..., None] * self.bO
        return sR, sM, ext

    # --------------------------------------------------------- geometry
    def exit_distance(self, r, mu):
        """Distance to the atmosphere's edge or the ground, and whether it
        was the ground."""
        disc_t = r * r * (mu * mu - 1.0) + self.Rt * self.Rt
        t_top = -r * mu + np.sqrt(np.maximum(disc_t, 0.0))
        disc_g = r * r * (mu * mu - 1.0) + self.Rg * self.Rg
        hits = (mu < 0.0) & (disc_g >= 0.0)
        t_ground = -r * mu - np.sqrt(np.maximum(disc_g, 0.0))
        return np.where(hits, t_ground, t_top), hits

    # ---------------------------------------------------- transmittance
    NH, NMU = 64, 512

    def _mu_of(self, x):
        # more resolution near the horizon
        s = 2.0 * x - 1.0
        return np.sign(s) * s * s

    def _x_of(self, mu):
        return 0.5 + 0.5 * np.sign(mu) * np.sqrt(np.abs(mu))

    def _transmittance_lut(self, steps=48):
        h = np.linspace(0.0, self.Rt - self.Rg, self.NH)
        mu = self._mu_of(np.linspace(0.0, 1.0, self.NMU))
        H, MU = np.meshgrid(h, mu, indexing="ij")
        r = self.Rg + H
        L, ground = self.exit_distance(r, MU)
        s = (np.arange(steps) + 0.5) / steps
        t = L[..., None] * s                               # (NH, NMU, S)
        rr = np.sqrt(r[..., None] ** 2 + t * t + 2 * r[..., None] * MU[..., None] * t)
        _, _, ext = self.media(rr - self.Rg)
        tau = ext.sum(axis=-2) * (L / steps)[..., None]
        T = np.exp(-tau)
        T[ground] = 0.0
        self.T_lut = T                                     # (NH, NMU, 3)

    def transmittance(self, h, mu):
        """Bilinear lookup; planet shadow is already 0 in the table."""
        fh = np.clip(h / (self.Rt - self.Rg), 0.0, 1.0) * (self.NH - 1)
        fm = np.clip(self._x_of(np.clip(mu, -1, 1)), 0.0, 1.0) * (self.NMU - 1)
        h0 = np.floor(fh).astype(int).clip(0, self.NH - 2)
        m0 = np.floor(fm).astype(int).clip(0, self.NMU - 2)
        a = (fh - h0)[..., None]
        b = (fm - m0)[..., None]
        T = self.T_lut
        return ((T[h0, m0] * (1 - b) + T[h0, m0 + 1] * b) * (1 - a)
                + (T[h0 + 1, m0] * (1 - b) + T[h0 + 1, m0 + 1] * b) * a)

    # ------------------------------------------------ multi-scattering
    NMS = 32

    def _multiscatter_lut(self, ndir=64, steps=20):
        h = np.linspace(0.0, self.Rt - self.Rg, self.NMS)
        mus = np.linspace(-1.0, 1.0, self.NMS)
        i = np.arange(ndir) + 0.5
        phi = np.arccos(1 - 2 * i / ndir)
        th = PI * (1 + 5 ** 0.5) * i
        dirs = np.stack([np.sin(phi) * np.cos(th), np.sin(phi) * np.sin(th), np.cos(phi)], -1)   # (D, 3)
        H, MUS = np.meshgrid(h, mus, indexing="ij")                                               # (NMS, NMS)
        r0 = self.Rg + H
        sun = np.stack([np.sqrt(1 - MUS ** 2), np.zeros_like(MUS), MUS], -1)                        # (NMS, NMS, 3)
        mu = dirs[:, 2][None, None, :].repeat(self.NMS, 0).repeat(self.NMS, 1)                      # (NMS, NMS, D)
        L, ground = self.exit_distance(r0[..., None], mu)
        s = (np.arange(steps) + 0.5) / steps
        t = L[..., None] * s                                                                        # (.., D, S)
        dt = (L / steps)[..., None]
        # positions relative to the planet centre
        px = t * dirs[None, None, :, 0, None]
        py = t * dirs[None, None, :, 1, None]
        pz = r0[..., None, None] + t * dirs[None, None, :, 2, None]
        rr = np.sqrt(px * px + py * py + pz * pz)
        hh = rr - self.Rg
        mus_p = (px * sun[..., 0, None, None] + pz * sun[..., 2, None, None]) / rr
        sR, sM, ext = self.media(hh)
        sig_s = sR + sM                                                                            # (.., D, S, 3)
        tau = np.cumsum(ext * dt[..., None], axis=-2) - ext * dt[..., None] * 0.5
        Tview = np.exp(-tau)
        Tsun = self.transmittance(hh, mus_p)
        iso = 1.0 / (4 * PI)
        L1 = (Tview * sig_s * Tsun * iso * dt[..., None]).sum(-2)                                   # (.., D, 3)
        fms = (Tview * sig_s * dt[..., None]).sum(-2)
        # ground bounce: Lambertian, lit by the sun through its own transmittance
        gx = L * dirs[None, None, :, 0]
        gy = L * dirs[None, None, :, 1]
        gz = r0[..., None] + L * dirs[None, None, :, 2]
        gr = np.sqrt(gx * gx + gy * gy + gz * gz)
        mus_g = (gx * sun[..., 0, None] + gz * sun[..., 2, None]) / gr
        Tg = self.transmittance(np.zeros_like(gr), mus_g)
        tau_g = (ext * dt[..., None]).sum(-2)
        albedo = np.asarray(self.p["ground_albedo"], float)
        Lg = np.exp(-tau_g) * Tg * np.maximum(mus_g, 0)[..., None] * albedo / PI
        L1 = L1 + np.where(ground[..., None], Lg, 0.0)
        L2 = L1.mean(-2)
        # f_ms: the chance light scatters again, averaged over the sphere with
        # the isotropic phase - mean over uniform directions of the integral
        f = fms.mean(-2)
        self.ms_lut = L2 / (1.0 - np.clip(f, 0.0, 0.99))                                         # (NMS, NMS, 3)

    def psi_ms(self, h, mus):
        fh = np.clip(h / (self.Rt - self.Rg), 0.0, 1.0) * (self.NMS - 1)
        fm = np.clip((mus + 1) * 0.5, 0.0, 1.0) * (self.NMS - 1)
        h0 = np.floor(fh).astype(int).clip(0, self.NMS - 2)
        m0 = np.floor(fm).astype(int).clip(0, self.NMS - 2)
        a = (fh - h0)[..., None]
        b = (fm - m0)[..., None]
        M = self.ms_lut
        return ((M[h0, m0] * (1 - b) + M[h0, m0 + 1] * b) * (1 - a)
                + (M[h0 + 1, m0] * (1 - b) + M[h0 + 1, m0 + 1] * b) * a)

    # --------------------------------------------------------- sky view
    def sky(self, view, sun, cam_alt=0.2, steps=32):
        """view (..., 3) unit, sun (3,) unit, z up; returns luminance (..., 3)."""
        view = np.asarray(view, float)
        sun = np.asarray(sun, float)
        r0 = self.Rg + cam_alt
        mu = view[..., 2]
        L, _ = self.exit_distance(r0, mu)
        # quadratic spacing: the dense air is near the viewer
        edges = (np.arange(steps + 1) / steps) ** 2
        t0 = L[..., None] * edges[:-1]
        t1 = L[..., None] * edges[1:]
        t = 0.5 * (t0 + t1)
        dt = t1 - t0
        px = t * view[..., 0, None]
        py = t * view[..., 1, None]
        pz = r0 + t * view[..., 2, None]
        rr = np.sqrt(px * px + py * py + pz * pz)
        hh = rr - self.Rg
        mus = (px * sun[0] + py * sun[1] + pz * sun[2]) / rr
        nu = (view @ sun)[..., None]
        pR = 3.0 / (16 * PI) * (1 + nu * nu)
        g = self.g
        pM = (1 - g * g) / (4 * PI * np.power(np.maximum(1 + g * g - 2 * g * nu, 1e-6), 1.5))
        sR, sM, ext = self.media(hh)
        Tsun = self.transmittance(hh, mus)
        ms = self.psi_ms(hh, mus) * self.p["ms_factor"]
        S = (sR * pR[..., None] + sM * pM[..., None]) * Tsun + (sR + sM) * ms
        seg = np.exp(-ext * dt[..., None])
        Tcam = np.cumprod(np.concatenate([np.ones_like(seg[..., :1, :]), seg[..., :-1, :]], -2), -2)
        # energy-conserving segment integral (S - S * e^-ext dt) / ext
        Sint = S * (1 - seg) / np.maximum(ext, 1e-8)
        lum = (Tcam * Sint).sum(-2)
        return lum * np.asarray(self.p["sun"], float) * np.asarray(self.p["luminance_factor"], float)


# ------------------------------------------------------------ sky-view LUT
LUT_W, LUT_H = 96, 48


def lut_directions(w=LUT_W, h=LUT_H):
    """Texel centres -> view directions. u: azimuth from the sun's azimuth,
    0..pi (the sky is mirror-symmetric about the sun's vertical plane). v:
    elevation, packed towards the horizon: v = 0.5 + 0.5 sign(el) sqrt(|el| / (pi/2))."""
    u = (np.arange(w) + 0.5) / w
    v = (np.arange(h) + 0.5) / h
    phi = u * PI
    s = 2 * v - 1
    el = np.sign(s) * s * s * (PI / 2)
    PHI, EL = np.meshgrid(phi, el)
    return np.stack([np.cos(EL) * np.cos(PHI), np.cos(EL) * np.sin(PHI), np.sin(EL)], -1)


def lut_tile(params, sun_elevation, cam_alt=0.2):
    """One tile, rows bottom-up (Blender pixel order). Sun at azimuth 0."""
    atm = Atmosphere(params)
    sun = np.array([np.cos(sun_elevation), 0.0, np.sin(sun_elevation)])
    return atm.sky(lut_directions(), sun, cam_alt)
