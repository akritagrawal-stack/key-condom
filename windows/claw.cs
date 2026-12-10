// Key Condom for Windows: the port of claw.swift (the macOS helper). Same commands, same JSON.
// A clear plastic condom hovers on the screen. It takes a key, rolls down over it, shakes it,
// carries it to a field and goes into the field with the key. The overlay gets the length of
// the key only and draws random characters: it never sees the key.
//
// Build: windows\build.cmd (the C# 5 compiler of the .NET Framework, on each Windows).
//
// Modes:
//   claw daemon            the overlay; takes commands from %USERPROFILE%\.keycondom\claw\in
//   claw rect              JSON: front app, mouse, focused element (only an element of the front app)
//   claw fields            JSON: text fields of the front window (labels only, never values); gives up after 6 s
//   claw focus <sel>       give the focus to a field (index or part of the label)
//   claw raise <app> [pids] bring the top window of an app (process name, app name or title) to the front, never one of pids
//   claw value <sel>       write the value of a field to stdout (for keycondom only)
//   claw pastekey          press Ctrl+V
//   claw trust             {"trusted": true}: Windows needs no permission
//   claw clipget           write the clipboard text to stdout (UTF-8)
//   claw clipset           put stdin (UTF-8) on the clipboard, not in the clipboard history
//   claw clipclear         clear the clipboard
//   claw ancestors <pid>   JSON: the pid and the pids of all its parents
//   claw frames <dir>      draw test sheets to PNG files, no window
//   claw app               the first-run window (app.html in a WebView2 control); exit 69 if there is no WebView2
//   claw open              claw app, and when it cannot open: keycondom onboard in a new console
//   claw webview           {"webview": true} and exit 0 when a WebView2 Runtime is on this computer, else false and exit 1
//   claw signin <url>      the publik sign-in page in a window; prints done (exit 0) or closed (exit 1); exit 69 if no WebView2
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace KeyCondom
{
    // ------------------------------------------------------------ maths

    struct P
    {
        public double X, Y;
        public P(double x, double y) { X = x; Y = y; }
    }

    struct R
    {
        public double X, Y, W, H;
        public R(double x, double y, double w, double h) { X = x; Y = y; W = w; H = h; }
        public double MinX { get { return X; } }
        public double MinY { get { return Y; } }
        public double MaxX { get { return X + W; } }
        public double MaxY { get { return Y + H; } }
        public double MidX { get { return X + W / 2; } }
        public double MidY { get { return Y + H / 2; } }
        public R Inset(double dx, double dy) { return new R(X + dx, Y + dy, W - 2 * dx, H - 2 * dy); }
    }

    static class M
    {
        public static double Clamp(double v, double a, double b) { return Math.Min(Math.Max(v, a), b); }
        public static double Lerp(double a, double b, double t) { return a + (b - a) * t; }
        public static double Hypot(double x, double y) { return Math.Sqrt(x * x + y * y); }
        public static double SS(double a, double b, double x)
        {
            double k = Math.Min(Math.Max((x - a) / (b - a), 0), 1);
            return k * k * (3 - 2 * k);
        }
        public static Func<double, double> BezierEase(double x1, double y1, double x2, double y2)
        {
            return delegate(double x)
            {
                if (x <= 0) return 0;
                if (x >= 1) return 1;
                double lo = 0, hi = 1, t = x;
                for (int i = 0; i < 24; i++)
                {
                    t = (lo + hi) / 2;
                    double bx = 3 * (1 - t) * (1 - t) * t * x1 + 3 * (1 - t) * t * t * x2 + t * t * t;
                    if (bx < x) lo = t; else hi = t;
                }
                return 3 * (1 - t) * (1 - t) * t * y1 + 3 * (1 - t) * t * t * y2 + t * t * t;
            };
        }
        public static readonly Func<double, double> FlightEase = BezierEase(0.45, 0, 0.2, 1);
        public static readonly Func<double, double> OpenEase = BezierEase(0.22, 1.12, 0.36, 1);
    }

    class Spring
    {
        public double x, v, to;
        readonly double k, c;
        public Spring(double x, double k, double c) { this.x = x; to = x; this.k = k; this.c = c; }
        public void Step(double dt) { v += (k * (to - x) - c * v) * dt; x += v * dt; }
    }

    class Gesture
    {
        public readonly double dur;
        readonly double[] at;
        readonly Dictionary<string, double>[] keys;
        public Gesture(double dur, double[] at, Dictionary<string, double>[] keys) { this.dur = dur; this.at = at; this.keys = keys; }
        static double Get(Dictionary<string, double> d, string p) { double v; return d.TryGetValue(p, out v) ? v : 0; }
        public double Value(double u, string p)
        {
            for (int i = 1; i < at.Length; i++)
            {
                if (u > at[i]) continue;
                double k = (u - at[i - 1]) / Math.Max(at[i] - at[i - 1], 1e-6);
                k = k * k * (3 - 2 * k);
                return M.Lerp(Get(keys[i - 1], p), Get(keys[i], p), k);
            }
            return 0;
        }
        static Dictionary<string, double> K() { return new Dictionary<string, double>(); }
        static Dictionary<string, double> K(string a, double av) { Dictionary<string, double> d = K(); d[a] = av; return d; }
        static Dictionary<string, double> K(string a, double av, string b, double bv) { Dictionary<string, double> d = K(a, av); d[b] = bv; return d; }
        public static readonly Dictionary<string, Gesture> All = new Dictionary<string, Gesture>
        {
            { "arrive", new Gesture(0.30, new double[] { 0, 0.18, 0.44, 1 }, new[] { K(), K("squash", 0.06), K("squash", -0.03), K() }) },
            { "gulp", new Gesture(0.62, new double[] { 0, 0.15, 0.36, 0.65, 1 }, new[] { K(), K("scale", 0.10, "squash", 0.08), K("scale", -0.10, "squash", -0.06), K("scale", 0.03), K() }) },
            { "done", new Gesture(0.56, new double[] { 0, 0.22, 0.48, 1 }, new[] { K(), K("scale", 0.06, "squash", -0.06), K("squash", 0.055), K() }) },
            { "wake", new Gesture(0.82, new double[] { 0, 0.28, 0.52, 1 }, new[] { K("scale", -0.05), K("scale", 0.075, "squash", -0.07), K("squash", 0.035), K() }) },
        };
    }

    /// One piece of the script: begin() gives the time, tick(u) runs with u from 0 to 1, end() runs at the end.
    class Beat
    {
        public Func<double> Begin;
        public Action<double> Tick;
        public Action End;
        public Beat(Func<double> begin, Action<double> tick = null, Action end = null) { Begin = begin; Tick = tick; End = end; }
    }

    /// One character of the load. The characters are random: the overlay never gets the real key.
    class Glyph
    {
        public GraphicsPath outline;          // the character, its middle at the origin, the baseline at y = 2.4
        public P p, v;                        // screen place when it is free, place in the film when it is inside
        public double rot;
        public P slot; public double slotRot;
        public P from, to;
        public double fromScale = 1;
        public double delay, t0;
        public double alpha = 1, scale = 1;
        public bool free, landed;
        public Glyph(GraphicsPath outline) { this.outline = outline; }
    }

    static class Glyphs
    {
        static readonly Dictionary<string, GraphicsPath> cache = new Dictionary<string, GraphicsPath>();
        static FontFamily family;
        /// The outline of a character in a bold monospace font of size 6.8 (as Menlo-Bold 6.8 on the Mac).
        public static GraphicsPath Outline(string ch)
        {
            GraphicsPath p;
            if (cache.TryGetValue(ch, out p)) return p;
            if (family == null)
            {
                try { family = new FontFamily("Consolas"); }
                catch (ArgumentException) { family = FontFamily.GenericMonospace; }
            }
            FontStyle style = family.IsStyleAvailable(FontStyle.Bold) ? FontStyle.Bold : FontStyle.Regular;
            const float size = 6.8f;
            p = new GraphicsPath();
            p.AddString(ch, family, (int)style, size, new PointF(0, 0), StringFormat.GenericTypographic);
            float ascent = size * family.GetCellAscent(style) / family.GetEmHeight(style);
            RectangleF b = p.GetBounds();
            float cx = b.Width > 0 ? b.X + b.Width / 2 : 0;
            using (Matrix m = new Matrix()) { m.Translate(-cx, 2.4f - ascent); p.Transform(m); }
            cache[ch] = p;
            return p;
        }
    }

    // ------------------------------------------------------------ drawing (GDI+, origin top left, y down)

    /// A thin layer over GDI+ with the calls of CoreGraphics that claw.swift uses.
    class G
    {
        public readonly Graphics g;
        public double alpha = 1;               // as CGContext.setAlpha: each color is multiplied by it
        readonly int surfW, surfH;
        readonly Stack<GraphicsState> states = new Stack<GraphicsState>();
        readonly Stack<double> alphas = new Stack<double>();

        public G(Graphics g, int w, int h)
        {
            this.g = g; surfW = w; surfH = h;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;
            g.CompositingQuality = CompositingQuality.Default;
            g.InterpolationMode = InterpolationMode.HighQualityBilinear;
        }

        public static float F(double v) { return (float)v; }
        public static PointF Pt(double x, double y) { return new PointF((float)x, (float)y); }
        public static PointF Pt(P p) { return new PointF((float)p.X, (float)p.Y); }

        public void Save() { states.Push(g.Save()); alphas.Push(alpha); }
        public void Restore() { g.Restore(states.Pop()); alpha = alphas.Pop(); }
        public void Translate(double x, double y) { g.TranslateTransform(F(x), F(y)); }
        public void Rotate(double r) { g.RotateTransform(F(r * 180.0 / Math.PI)); }
        public void Scale(double x, double y) { g.ScaleTransform(F(x), F(y)); }

        public Color C(double r, double gg, double b) { return C(r, gg, b, 1); }
        public Color C(double r, double gg, double b, double a)
        {
            int A = (int)Math.Round(M.Clamp(a * alpha, 0, 1) * 255);
            return Color.FromArgb(A, (int)r, (int)gg, (int)b);
        }

        public double DevScale()
        {
            float[] e;
            using (Matrix m = g.Transform) e = m.Elements;
            return Math.Sqrt(Math.Abs(e[0] * e[3] - e[1] * e[2]));
        }

        // ---- paths
        public static GraphicsPath Line(double x0, double y0, double x1, double y1)
        {
            GraphicsPath p = new GraphicsPath();
            p.AddLine(F(x0), F(y0), F(x1), F(y1));
            return p;
        }
        public static void AddQuad(GraphicsPath p, P a, P c, P b)
        {
            p.AddBezier(Pt(a), Pt(a.X + (c.X - a.X) * 2 / 3, a.Y + (c.Y - a.Y) * 2 / 3),
                        Pt(b.X + (c.X - b.X) * 2 / 3, b.Y + (c.Y - b.Y) * 2 / 3), Pt(b));
        }
        public static GraphicsPath Quad(P a, P c, P b) { GraphicsPath p = new GraphicsPath(); AddQuad(p, a, c, b); return p; }
        public static GraphicsPath RoundRect(double x, double y, double w, double h, double r)
        {
            GraphicsPath p = new GraphicsPath();
            r = Math.Min(r, Math.Min(w, h) / 2);
            if (r <= 0.01) { p.AddRectangle(new RectangleF(F(x), F(y), F(w), F(h))); return p; }
            float d = F(2 * r);
            p.AddArc(F(x), F(y), d, d, 180, 90);
            p.AddArc(F(x + w) - d, F(y), d, d, 270, 90);
            p.AddArc(F(x + w) - d, F(y + h) - d, d, d, 0, 90);
            p.AddArc(F(x), F(y + h) - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }
        public static GraphicsPath Polygon(PointF[] pts) { GraphicsPath p = new GraphicsPath(); p.AddPolygon(pts); return p; }

        // ---- paint
        public static Pen MakePen(Color c, double w, bool round)
        {
            Pen pen = new Pen(c, F(w));
            if (round) { pen.StartCap = LineCap.Round; pen.EndCap = LineCap.Round; pen.LineJoin = LineJoin.Round; }
            return pen;
        }
        public void Fill(GraphicsPath p, Color c) { if (c.A == 0) return; using (SolidBrush b = new SolidBrush(c)) g.FillPath(b, p); }
        public void FillRect(double x, double y, double w, double h, Color c)
        {
            using (SolidBrush b = new SolidBrush(c)) g.FillRectangle(b, F(x), F(y), F(w), F(h));
        }
        public void FillEllipse(double x, double y, double w, double h, Color c)
        {
            using (SolidBrush b = new SolidBrush(c)) g.FillEllipse(b, F(x), F(y), F(w), F(h));
        }
        /// Punch a clear hole (CoreGraphics blend mode .clear).
        public void ClearEllipse(double x, double y, double w, double h)
        {
            CompositingMode old = g.CompositingMode;
            g.CompositingMode = CompositingMode.SourceCopy;
            using (SolidBrush b = new SolidBrush(Color.Transparent)) g.FillEllipse(b, F(x), F(y), F(w), F(h));
            g.CompositingMode = old;
        }
        public void Stroke(GraphicsPath p, Color c, double w, bool round)
        {
            if (c.A == 0) return;
            using (Pen pen = MakePen(c, w, round)) g.DrawPath(pen, p);
        }
        /// A dashed line; the dash lengths are in user units as in CoreGraphics (GDI+ counts them in pen widths).
        public void StrokeDash(GraphicsPath p, Color c, double w, double on, double off)
        {
            if (c.A == 0) return;
            using (Pen pen = new Pen(c, F(w)))
            {
                pen.DashCap = DashCap.Flat;
                pen.DashPattern = new float[] { F(on / w), F(off / w) };
                g.DrawPath(pen, p);
            }
        }
        public void Clip(GraphicsPath p) { g.SetClip(p, CombineMode.Intersect); }
        public void ClipRect(double x, double y, double w, double h)
        {
            g.IntersectClip(new RectangleF(F(x), F(y), F(Math.Max(w, 0)), F(Math.Max(h, 0))));
        }

        /// A linear gradient in `path`, with the end colors past the ends (as drawsBefore/AfterLocation).
        public void FillLinear(GraphicsPath path, double x0, double y0, double x1, double y1, double[] pos, Color[] cols)
        {
            double dx = x1 - x0, dy = y1 - y0, l2 = dx * dx + dy * dy;
            if (l2 < 1e-9) return;
            RectangleF b = path.GetBounds();
            double tmin = 0, tmax = 1;
            PointF[] cs = { new PointF(b.Left, b.Top), new PointF(b.Right, b.Top), new PointF(b.Left, b.Bottom), new PointF(b.Right, b.Bottom) };
            foreach (PointF c in cs)
            {
                double tt = ((c.X - x0) * dx + (c.Y - y0) * dy) / l2;
                tmin = Math.Min(tmin, tt); tmax = Math.Max(tmax, tt);
            }
            tmin -= 0.01; tmax += 0.01;
            double span = tmax - tmin;
            List<float> ps = new List<float>(); List<Color> cl = new List<Color>();
            ps.Add(0); cl.Add(cols[0]);
            for (int i = 0; i < pos.Length; i++) { ps.Add(F((pos[i] - tmin) / span)); cl.Add(cols[i]); }
            ps.Add(1); cl.Add(cols[cols.Length - 1]);
            PointF s = Pt(x0 + dx * tmin, y0 + dy * tmin), e = Pt(x0 + dx * tmax, y0 + dy * tmax);
            using (LinearGradientBrush br = new LinearGradientBrush(s, e, cols[0], cols[cols.Length - 1]))
            {
                ColorBlend blend = new ColorBlend(ps.Count);
                blend.Colors = cl.ToArray();
                blend.Positions = ps.ToArray();
                br.InterpolationColors = blend;
                br.WrapMode = WrapMode.TileFlipXY;
                g.FillPath(br, path);
            }
        }

        /// One box blur pass over an alpha mask, along x or y. Outside the mask the alpha is 0.
        static void Box(float[] src, float[] dst, int w, int h, int r, bool alongX)
        {
            float inv = 1f / (2 * r + 1);
            int n = alongX ? w : h, lines = alongX ? h : w, step = alongX ? 1 : w, next = alongX ? w : 1;
            for (int l = 0; l < lines; l++)
            {
                int b0 = l * next;
                float acc = 0;
                for (int i = 0; i <= r && i < n; i++) acc += src[b0 + i * step];
                for (int i = 0; i < n; i++)
                {
                    dst[b0 + i * step] = acc * inv;
                    int add = i + r + 1, sub = i - r;
                    if (add < n) acc += src[b0 + add * step];
                    if (sub >= 0) acc -= src[b0 + sub * step];
                }
            }
        }

        /// A soft shadow of `p` (seen through the clips `clipRect` and `clipPath`, if given), as CGContext.setShadow
        /// makes it: offset and Gaussian blur in device pixels (times the screen scale). The shadow is a blurred
        /// mask: three box blur passes are near a Gaussian with sigma = blur / 2.
        public void Shadow(GraphicsPath p, double dx, double dy, double blur, Color c, RectangleF? clipRect = null, GraphicsPath clipPath = null)
        {
            if (c.A == 0) return;
            dx *= Sim.D; dy *= Sim.D; blur *= Sim.D;
            using (Matrix m = g.Transform)
            {
                RectangleF b = p.GetBounds(m);
                int pad = (int)Math.Ceiling(blur * 1.5) + 2;
                int bx = Math.Max(0, (int)Math.Floor(b.Left + dx) - pad), by = Math.Max(0, (int)Math.Floor(b.Top + dy) - pad);
                int ex = Math.Min(surfW, (int)Math.Ceiling(b.Right + dx) + pad), ey = Math.Min(surfH, (int)Math.Ceiling(b.Bottom + dy) + pad);
                int bw = ex - bx, bh = ey - by;
                if (bw <= 0 || bh <= 0 || (long)bw * bh > 4000000) return;
                using (Bitmap bmp = new Bitmap(bw, bh, PixelFormat.Format32bppPArgb))
                {
                    using (Graphics mg = Graphics.FromImage(bmp))
                    {
                        mg.SmoothingMode = SmoothingMode.AntiAlias;
                        mg.PixelOffsetMode = PixelOffsetMode.HighQuality;
                        m.Translate(F(dx - bx), F(dy - by), MatrixOrder.Append);
                        mg.Transform = m;
                        if (clipRect.HasValue) mg.IntersectClip(clipRect.Value);
                        if (clipPath != null) mg.SetClip(clipPath, CombineMode.Intersect);
                        using (SolidBrush br = new SolidBrush(Color.Black)) mg.FillPath(br, p);
                    }
                    Rectangle all = new Rectangle(0, 0, bw, bh);
                    BitmapData d = bmp.LockBits(all, ImageLockMode.ReadWrite, PixelFormat.Format32bppPArgb);
                    try
                    {
                        int stride = d.Stride;
                        byte[] px = new byte[stride * bh];
                        Marshal.Copy(d.Scan0, px, 0, px.Length);
                        float[] a = new float[bw * bh], tmp = new float[bw * bh];
                        for (int y = 0; y < bh; y++)
                            for (int x = 0; x < bw; x++) a[y * bw + x] = px[y * stride + x * 4 + 3];
                        double sigma = blur / 2;
                        if (sigma >= 0.5)
                        {
                            int r = Math.Max(1, (int)Math.Round((Math.Sqrt(12 * sigma * sigma / 3 + 1) - 1) / 2));
                            for (int k = 0; k < 3; k++) { Box(a, tmp, bw, bh, r, true); Box(tmp, a, bw, bh, r, false); }
                        }
                        for (int y = 0; y < bh; y++)
                        {
                            for (int x = 0; x < bw; x++)
                            {
                                float al = a[y * bw + x] / 255f * c.A;     // premultiplied color
                                int o = y * stride + x * 4;
                                px[o] = (byte)Math.Min(255, c.B * al / 255f + 0.5f);
                                px[o + 1] = (byte)Math.Min(255, c.G * al / 255f + 0.5f);
                                px[o + 2] = (byte)Math.Min(255, c.R * al / 255f + 0.5f);
                                px[o + 3] = (byte)Math.Min(255, al + 0.5f);
                            }
                        }
                        Marshal.Copy(px, 0, d.Scan0, px.Length);
                    }
                    finally { bmp.UnlockBits(d); }
                    GraphicsState s = g.Save();
                    // as in CoreGraphics, the clip also cuts the shadow (GDI+ keeps the clip in device space)
                    if (clipRect.HasValue) g.IntersectClip(clipRect.Value);
                    if (clipPath != null) g.SetClip(clipPath, CombineMode.Intersect);
                    g.ResetTransform();
                    g.PixelOffsetMode = PixelOffsetMode.Half;
                    g.InterpolationMode = InterpolationMode.NearestNeighbor;
                    g.DrawImage(bmp, new Rectangle(bx, by, bw, bh), 0, 0, bw, bh, GraphicsUnit.Pixel);
                    g.Restore(s);
                }
            }
        }

        /// A soft glow round a line (a shadow with no offset under a stroke). The blur is in device pixels.
        public void Glow(GraphicsPath p, double width, double blur, Color c, bool round)
        {
            if (c.A == 0) return;
            if (blur * Sim.D >= 3)
            {
                // a wide glow: the blurred shadow of the stroke itself
                using (GraphicsPath wide = (GraphicsPath)p.Clone())
                using (Pen pen = MakePen(Color.Black, width, round))
                {
                    wide.Widen(pen);
                    wide.FillMode = FillMode.Winding;
                    Shadow(wide, 0, 0, blur, c);
                }
                return;
            }
            double s = DevScale();
            if (s < 1e-9) return;
            double bl = blur * Sim.D / s;
            for (int i = 3; i >= 1; i--)
                using (Pen pen = MakePen(Color.FromArgb(Math.Max(1, c.A / 5), c), width + bl * i * 0.7, round)) g.DrawPath(pen, p);
        }

        /// A transparency layer: `draw` paints into its own bitmap, then the bitmap goes on with the alpha `a`.
        /// (x, y, w, h) is a box in user units that holds all of the drawing.
        public void Layer(double a, double x, double y, double w, double h, Action<G> draw)
        {
            if (a >= 0.999 && alpha >= 0.999) { draw(this); return; }
            if (a * alpha <= 0.002) return;
            PointF[] pts = { Pt(x, y), Pt(x + w, y), Pt(x, y + h), Pt(x + w, y + h) };
            using (Matrix m = g.Transform) m.TransformPoints(pts);
            float minx = float.MaxValue, miny = float.MaxValue, maxx = float.MinValue, maxy = float.MinValue;
            foreach (PointF q in pts) { minx = Math.Min(minx, q.X); miny = Math.Min(miny, q.Y); maxx = Math.Max(maxx, q.X); maxy = Math.Max(maxy, q.Y); }
            int bx = (int)Math.Floor(Math.Max(minx, 0)), by = (int)Math.Floor(Math.Max(miny, 0));
            int ex = (int)Math.Ceiling(Math.Min(maxx, surfW)), ey = (int)Math.Ceiling(Math.Min(maxy, surfH));
            int bw = ex - bx, bh = ey - by;
            if (bw <= 0 || bh <= 0) return;
            using (Bitmap bmp = new Bitmap(bw, bh, PixelFormat.Format32bppPArgb))
            using (Graphics lg = Graphics.FromImage(bmp))
            {
                G sub = new G(lg, bw, bh);
                using (Matrix mm = g.Transform) { mm.Translate(-bx, -by, MatrixOrder.Append); lg.Transform = mm; }
                draw(sub);
                lg.Flush(FlushIntention.Sync);
                GraphicsState s = g.Save();
                g.ResetTransform();
                g.PixelOffsetMode = PixelOffsetMode.Half;
                g.InterpolationMode = InterpolationMode.NearestNeighbor;
                ColorMatrix cm = new ColorMatrix();
                cm.Matrix33 = F(a * alpha);
                using (ImageAttributes ia = new ImageAttributes())
                {
                    ia.SetColorMatrix(cm);
                    g.DrawImage(bmp, new Rectangle(bx, by, bw, bh), 0, 0, bw, bh, GraphicsUnit.Pixel, ia);
                }
                g.Restore(s);
            }
        }
    }

    // ------------------------------------------------------------ the condom

    class Sim
    {
        public static double Z = 1.5;   // size on the screen
        public static double D = 1;     // screen pixels for one point (the DPI scale of the screen)

        public double t;
        public P home, pos, prev;
        public Spring roll = new Spring(0, 70, 13);       // 0 = rolled up, 1 = over the whole key
        public Spring scale = new Spring(1, 260, 28);
        public Spring squash = new Spring(0, 220, 10);    // rubber: it jiggles after a move
        public Spring lean = new Spring(0, 180, 24);
        public Spring swing = new Spring(0, 85, 8.5);     // the key inside moves late
        public Spring bend = new Spring(0, 60, 4.5);      // the whole film flops to the side
        public Spring bend2 = new Spring(0, 110, 6);      // and makes an S shape
        public Spring alpha = new Spring(0, 120, 21);
        public Spring hover = new Spring(1, 60, 13);
        public Spring tilt = new Spring(0, 200, 22);      // -pi/2 = it lies on its side, the open end to the right
        public Spring stretch = new Spring(0, 520, 20);   // extra length when it is pulled over a row of characters
        public double evert;                              // 0 = normal, 1 = turned inside out through its own rim
        public double flutter;                            // phase of the wrinkles in the film
        public double act;                                // how much the film is moved at this time

        /// The load: characters cut from the source, on the way in, in the film, on the way out.
        public enum Load { None, Source, Swallow, Gather, Bag, Pour }
        public Load load = Load.None;
        public double loadT;
        public List<Glyph> glyphs = new List<Glyph>();
        public int landed;
        public double jumble;
        public ulong seed = 88172645463325252UL;
        public string demoText;                           // the demo only: the characters of the fake key on the fake dashboard
        public R? cut;                                    // the place the characters are cut from
        public double cutT;
        public double? cutOut;
        public HashSet<string> held = new HashSet<string>();
        public double? trashT;                            // the bin at the end
        public double? trashShut;
        public double spin;

        public R? field;
        public double fieldT;
        public double? fieldOut;
        public bool fieldDone;
        public double? clipY;
        public double? shakeT;
        public double shakeRot, shakeX, shakeY;
        Gesture gesture; double gestureT;
        public double? pouchT;                            // the foil pouch that the condom comes out of

        public List<Beat> steps = new List<Beat>();
        bool stepBegun;
        double stepStart, stepDur;
        public bool done;
        public Action<string> onContact = delegate { };

        bool snapping;
        double thinNow = 1;                               // rubber gets thin when it is pulled long

        public Sim(P home) { this.home = home; pos = home; prev = home; }

        public bool Wide
        {
            get
            {
                return pouchT.HasValue || trashT.HasValue || cut.HasValue || load == Load.Source || load == Load.Swallow
                    || load == Load.Gather || load == Load.Pour || Math.Abs(stretch.x) > 0.5;
            }
        }
        public bool Busy { get { return Wide || steps.Count > 0 || gesture != null || field.HasValue || act > 0.05 || Math.Abs(bend.v) > 1; } }

        // ---- script pieces

        void Play(string name) { Gesture ge; if (Gesture.All.TryGetValue(name, out ge)) { gesture = ge; gestureT = t; } }
        void Appear()
        {
            done = false;
            if (alpha.to == 0) { alpha.to = 1; pos = home; prev = home; Play("wake"); }
        }
        double Rnd()
        {
            seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17;
            return (double)(seed % 100000) / 100000;
        }
        /// Place number `i` of `n` in the film: three columns, so that the characters do not hide each other.
        P Cell(int i, int n)
        {
            double rows = (n + 2) / 3, col = i % 3, row = i / 3;
            double x = (col - 1) * 5.6 + (Rnd() - 0.5) * 1.8;
            double y = -16.5 + (row + 0.5) * 30 / rows + (Rnd() - 0.5) * 2.4;
            return new P(x, y);
        }
        void MakeGlyphs(int count)
        {
            int n = Math.Min(Math.Max(count, 6), 16);
            const string set = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789";
            glyphs = new List<Glyph>();
            for (int i = 0; i < n; i++)
            {
                string ch = i % 5 == 3 ? "-" : set[(int)(Rnd() * set.Length) % set.Length].ToString();
                if (demoText != null && i < demoText.Length) ch = demoText[i].ToString();
                Glyph gl = new Glyph(Glyphs.Outline(ch));
                gl.slotRot = (Rnd() - 0.5) * 1.6;
                glyphs.Add(gl);
            }
            for (int i = 0; i < n; i++) glyphs[i].slot = Cell((i * 7 + 3) % n, n);
        }
        public void ShowWrapped(int count)
        {
            if (glyphs.Count == 0) MakeGlyphs(count);
            load = Load.Bag; roll.x = 1; roll.to = 1; roll.v = 0; evert = 0;
            foreach (Glyph gl in glyphs) { gl.p = gl.slot; gl.rot = gl.slotRot; gl.free = false; gl.alpha = 1; gl.scale = 1; }
        }
        void StopShake() { shakeT = null; shakeRot = 0; shakeX = 0; shakeY = 0; }

        Beat Fly(Func<P> dest)
        {
            P a = new P(), b = new P(), c = new P();
            return new Beat(() =>
            {
                a = pos; b = dest();
                double d = M.Hypot(b.X - a.X, b.Y - a.Y);
                c = new P((a.X + b.X) / 2, (a.Y + b.Y) / 2 - Math.Min(d * 0.18, 90 * D));
                return d < 1 ? 0 : M.Clamp(d / (900 * D), 0.5, 1.1);
            }, u =>
            {
                double e = M.FlightEase(u);
                double wa = (1 - e) * (1 - e), wc = 2 * (1 - e) * e, wb = e * e;
                pos = new P(wa * a.X + wc * c.X + wb * b.X, wa * a.Y + wc * c.Y + wb * b.Y);
            });
        }
        Beat Move(P dest, double dur)
        {
            P a = new P();
            return new Beat(() => { a = pos; return dur; }, u =>
            {
                double e = M.FlightEase(u);
                pos = new P(a.X + (dest.X - a.X) * e, a.Y + (dest.Y - a.Y) * e);
            });
        }
        /// A shake like a hand does it: fast, not regular, and it fades.
        Beat Shake() { return new Beat(() => { shakeT = t; return 0.9; }, null, StopShake); }
        Beat Rest() { return new Beat(() => { Play("arrive"); return 0.3; }); }
        /// The end: a bin comes at the corner, the condom is thrown in, the lid shuts, the bin goes.
        List<Beat> Finish()
        {
            bool go = false;
            P a = new P();
            List<Beat> list = new List<Beat>();
            list.Add(new Beat(() =>
            {
                go = held.Count == 0 && alpha.to > 0;
                if (!go) return 0;
                trashT = t; trashShut = null;
                return 0.45;
            }));
            list.Add(new Beat(() =>
            {
                if (!go) return 0;
                a = pos; clipY = home.Y + 115 * Z;
                return 0.62;
            }, u =>
            {
                if (!go) return;
                P b = new P(home.X, home.Y + 112 * Z), c = new P((a.X + b.X) / 2 - 26 * Z, a.Y - 62 * Z);
                double e = u, wa = (1 - e) * (1 - e), wc = 2 * (1 - e) * e, wb = e * e;
                pos = new P(wa * a.X + wc * c.X + wb * b.X, wa * a.Y + wc * c.Y + wb * b.Y);
                spin = -u * 5.2;
            }, () =>
            {
                if (!go) return;
                alpha.x = 0; alpha.to = 0; alpha.v = 0;
                clipY = null; spin = 0; load = Load.None; evert = 0; tilt.x = 0; tilt.to = 0;
                pos = home; prev = home;
                trashShut = t;
            }));
            list.Add(new Beat(() => go ? 0.95 : 0, null, () =>
            {
                if (go) { trashT = null; trashShut = null; }
                if (held.Count == 0) { done = true; load = Load.None; }
            }));
            return list;
        }

        // ---- commands

        /// Take the characters and wrap them. `source` is the place of the key on the screen: the
        /// characters are cut out of it. null = they come at the condom. `count` = length of the key.
        public void Grab(string name, R? source, int count)
        {
            bool carrying = held.Count > 0;
            held.Add(name);
            if (carrying)
            {
                steps.Add(new Beat(() => { Appear(); return 0; }));
                steps.Add(Shake());
                return;
            }
            // A new condom comes in a foil pouch. The pouch tears open and the rolled condom comes out.
            bool pouch = false;
            steps.Add(new Beat(() =>
            {
                pouch = alpha.to == 0;
                load = Load.None; evert = 0; roll.x = 0; roll.to = 0; roll.v = 0;
                if (!pouch) { Appear(); return 0; }
                done = false; pouchT = t; pos = home; prev = home;
                return 0.98;
            }));
            steps.Add(new Beat(() =>
            {
                if (!pouch) return 0;
                alpha.x = 1; alpha.to = 1; alpha.v = 0;
                return 0.32;
            }, u => { if (pouch) pos = new P(home.X, home.Y - 52 * Z * M.FlightEase(u)); }));
            if (source.HasValue)
            {
                // The row of characters starts at the left of the field. The condom lies down on the row,
                // tip at the left, stretches to the end of the field, and snaps back with all of them.
                R r = source.Value;
                double left = r.MinX + 8 * D, right = r.MaxX - 8 * D;
                P side = new P(left + 34 * Z, r.MidY);
                P up = new P(Math.Min(Math.Max(left + 60 * Z, side.X), Math.Max(right - 20 * Z, side.X)), r.MinY - 40 * Z);
                P a = new P();
                steps.Add(Fly(() => new P(side.X, r.MinY - 44 * Z)));
                // the cut: a dashed line runs round the source, the characters come loose
                steps.Add(new Beat(() =>
                {
                    MakeGlyphs(count);
                    int n = glyphs.Count;
                    double row = Math.Max(Math.Min(right - left - 16 * D, n * 7.5 * Z), 40 * D);
                    for (int i = 0; i < n; i++)
                    {
                        Glyph gl = glyphs[i];
                        gl.from = new P(left + 8 * D + row * (i + 0.5) / n, r.MidY);
                        gl.p = gl.from; gl.scale = 0; gl.rot = 0; gl.free = false;
                    }
                    load = Load.Source; loadT = t;
                    cut = r; cutT = t; cutOut = null;
                    return 0.55;
                }));
                // sideways and down on the row
                steps.Add(new Beat(() =>
                {
                    snapping = false; load = Load.Swallow; tilt.to = -Math.PI / 2; roll.to = 1; a = pos;
                    return 0.36;
                }, u =>
                {
                    double e = M.FlightEase(u);
                    pos = new P(a.X + (side.X - a.X) * e, a.Y + (side.Y - a.Y) * e);
                }));
                // the stretch, almost to the size of the field
                steps.Add(new Beat(() =>
                {
                    stretch.to = Math.Max(0, (right - side.X) / Z - 19);
                    return 0.3;
                }, null, () => { cutOut = t; }));
                // the snap
                steps.Add(new Beat(() => { snapping = true; stretch.to = 0; Play("gulp"); return 0.36; }, null, () =>
                {
                    snapping = false;
                    foreach (Glyph gl in glyphs)
                    {
                        double dx = gl.p.X - pos.X, dy = gl.p.Y - pos.Y;
                        gl.p = new P(Math.Min(Math.Max(-dy / Z, -6), 6), Math.Min(Math.Max(dx / Z, -17), 16));
                        gl.v = new P(); gl.free = false; gl.scale = 1;
                    }
                    load = Load.Bag;
                }));
                // it is brought up
                steps.Add(new Beat(() => { tilt.to = 0; a = pos; return 0.42; }, u =>
                {
                    double e = M.FlightEase(u);
                    pos = new P(a.X + (up.X - a.X) * e, a.Y + (up.Y - a.Y) * e);
                }));
            }
            else
            {
                // no place on the screen: the characters come together at the corner
                P clump = home;
                steps.Add(Fly(() => new P(clump.X, clump.Y - 30 * Z)));
                steps.Add(new Beat(() =>
                {
                    MakeGlyphs(count);
                    for (int i = 0; i < glyphs.Count; i++)
                    {
                        Glyph gl = glyphs[i];
                        gl.p = clump; gl.scale = 0;
                        gl.from = clump; gl.fromScale = 0;
                        gl.to = new P(clump.X + gl.slot.X * Z, clump.Y + gl.slot.Y * Z);
                        gl.delay = i * 0.022;
                    }
                    load = Load.Gather; loadT = t;
                    return 0.5 + glyphs.Count * 0.022;
                }));
                steps.Add(Move(clump, 0.2));
                steps.Add(new Beat(() => { roll.to = 1; return 0.6; }, null, () =>
                {
                    load = Load.Bag;
                    foreach (Glyph gl in glyphs) { gl.p = gl.slot; gl.v = new P(); }
                }));
            }
            steps.Add(Shake());
            steps.Add(Fly(() => home));
            steps.Add(Rest());
        }

        /// Carry the load to a field. Over the field the film turns inside out through its own rim and
        /// a shake pours the characters into the field. The film stays; it flips back at home.
        /// `onContact(id)` fires when half of the characters are in the field.
        public void Put(string id, R rect, int count)
        {
            double x = rect.MinX + Math.Min(rect.W / 2, 28 * D);
            P over = new P(x, rect.MinY - (19 + 53 + 5) * Z);
            bool fired = false;
            steps.Add(new Beat(() =>
            {
                Appear();
                if (load != Load.Bag) ShowWrapped(count);
                field = rect; fieldT = t; fieldOut = null; fieldDone = false;
                return 0.12;
            }));
            steps.Add(Fly(() => over));
            steps.Add(new Beat(() =>
            {
                shakeT = t; load = Load.Pour; loadT = t; landed = 0;
                int n = glyphs.Count;
                double stepX = Math.Min(7 * Z, (rect.W - 20 * D) / Math.Max(n, 1));
                for (int i = 0; i < n; i++)
                {
                    Glyph gl = glyphs[i];
                    gl.free = false; gl.landed = false;
                    gl.delay = 0.25 + i * 0.035;
                    gl.to = new P(rect.MinX + 12 * D + stepX * i, rect.MidY);
                }
                return 1.1;
            }, u =>
            {
                evert = M.FlightEase(Math.Min(u / 0.8, 1));
                if (!fired && landed * 2 >= glyphs.Count) { fired = true; onContact(id); }
            }, () =>
            {
                if (!fired) onContact(id);
                StopShake(); evert = 1; load = Load.None; fieldDone = true;
            }));
            steps.Add(new Beat(() => 0.45, null, () => { fieldOut = t; }));
            steps.Add(Fly(() => home));
            steps.Add(new Beat(() => 0.5, u => { evert = 1 - M.FlightEase(u); }, () => { evert = 0; }));
            steps.Add(new Beat(() =>
            {
                if (held.Count > 0)
                {
                    ShowWrapped(count);
                    foreach (Glyph gl in glyphs) gl.scale = 0;
                }
                return 0.3;
            }));
            steps.AddRange(Finish());
        }

        public void Drop(string name)
        {
            held.Remove(name);
            steps.AddRange(Finish());
        }

        // ---- time

        void UpdateGlyphs(double dt)
        {
            int n = glyphs.Count;
            double h = dt;
            if (n == 0) return;
            switch (load)
            {
                case Load.None:
                    break;
                case Load.Source:
                    for (int i = 0; i < n; i++)
                    {
                        double e = M.OpenEase(M.Clamp((t - loadT - 0.1 - i * 0.014) / 0.18, 0, 1));
                        glyphs[i].scale = e;
                        glyphs[i].p = new P(glyphs[i].from.X, glyphs[i].from.Y - 5 * D * e);
                    }
                    break;
                case Load.Swallow:
                    {
                        // the open end goes over the row; when it snaps back it takes each character with it
                        double rimX = Math.Max(pos.X + (19 + stretch.x) * Z - 8 * Z, pos.X - 14 * Z);
                        for (int i = 0; i < n; i++)
                        {
                            Glyph gl = glyphs[i];
                            gl.scale += (1 - gl.scale) * Math.Min(1, h * 20);
                            if (snapping && gl.p.X > rimX)
                            {
                                gl.free = true;
                                gl.p.X = rimX - (i % 4) * 2.2 * Z;
                                gl.p.Y = gl.from.Y + Math.Sin(i * 2.3 + t * 30) * 2.6 * Z;
                                gl.rot += h * (i % 2 == 0 ? 14 : -14);
                            }
                        }
                    }
                    break;
                case Load.Gather:
                    for (int i = 0; i < n; i++)
                    {
                        Glyph gl = glyphs[i];
                        double u = M.Clamp((t - loadT - gl.delay) / 0.45, 0, 1);
                        double e = M.FlightEase(u), arc = Math.Sin(Math.PI * u);
                        P a = gl.from, b = gl.to;
                        gl.p = new P(a.X + (b.X - a.X) * e, a.Y + (b.Y - a.Y) * e - arc * 12 * Z);
                        gl.rot = gl.slotRot * e + arc * (i % 2 == 0 ? 1.5 : -1.5);
                        gl.scale = gl.fromScale + (1 - gl.fromScale) * e;
                    }
                    break;
                case Load.Bag:
                case Load.Pour:
                    {
                        // the jumble: now and then some characters get a new place; more often when the film moves
                        jumble += dt * (0.12 + act * 3.2);
                        if (jumble > 0.1)
                        {
                            jumble = 0;
                            for (int k = 0; k < 2; k++)
                            {
                                int a = (int)(Rnd() * n) % n, b = (int)(Rnd() * n) % n;
                                P sa = glyphs[a].slot; glyphs[a].slot = glyphs[b].slot; glyphs[b].slot = sa;   // two characters change places
                                glyphs[a].slotRot = (Rnd() - 0.5) * 1.8; glyphs[b].slotRot = (Rnd() - 0.5) * 1.8;
                            }
                        }
                        double tipY = -34 + evert * 106;      // in a flip the tip comes down and pushes the load out
                        for (int i = 0; i < n; i++)
                        {
                            Glyph gl = glyphs[i];
                            if (gl.free)
                            {
                                double u = M.Clamp((t - gl.t0) / 0.42, 0, 1);
                                gl.p = new P(gl.from.X + (gl.to.X - gl.from.X) * u, gl.from.Y + (gl.to.Y - gl.from.Y) * u * u);
                                gl.rot += h * (i % 2 == 0 ? 9 : -9) * (1 - u);
                                gl.rot *= 1 - Math.Min(1, h * 6 * u);
                                gl.alpha = u > 0.8 ? 1 - (u - 0.8) / 0.2 : 1;
                                if (u >= 1 && !gl.landed) { gl.landed = true; landed += 1; }
                            }
                            else if (load == Load.Pour && t - loadT >= gl.delay)
                            {
                                gl.free = true; gl.t0 = t;
                                gl.from = new P(pos.X + gl.p.X * 0.6 * Z + shakeX, pos.Y + 21 * Z);
                                gl.p = gl.from;
                            }
                            else
                            {
                                gl.v.X += ((gl.slot.X - gl.p.X) * 80 - gl.v.X * 8) * h;
                                gl.v.Y += ((gl.slot.Y - gl.p.Y) * 80 - gl.v.Y * 8) * h;
                                gl.p.X += gl.v.X * h; gl.p.Y += gl.v.Y * h;
                                gl.p.Y = Math.Min(Math.Max(gl.p.Y, tipY + 10), 16);
                                gl.rot += (gl.slotRot - gl.rot) * Math.Min(1, h * 9);
                                gl.scale += (1 - gl.scale) * Math.Min(1, h * 14);
                            }
                        }
                    }
                    break;
            }
        }

        static readonly double[] amps = { 1.0, 0.72, 1.12, 0.58, 0.95, 0.66, 0.88, 0.5, 0.8, 0.6, 0.7, 0.5 };

        public void Advance(double dt)
        {
            t += dt;
            while (steps.Count > 0)
            {
                Beat s = steps[0];
                if (!stepBegun) { stepDur = s.Begin(); stepStart = t; stepBegun = true; }
                double u = stepDur <= 0 ? 1 : Math.Min((t - stepStart) / stepDur, 1);
                if (s.Tick != null) s.Tick(u);
                if (u < 1) break;
                if (s.End != null) s.End();
                steps.RemoveAt(0); stepBegun = false;
            }
            if (shakeT.HasValue)
            {
                double tau = t - shakeT.Value, u = M.Clamp(tau / 0.9, 0, 1);
                double env = Math.Pow(Math.Max(0, Math.Sin(Math.PI * u)), 0.8);
                double phase = 2 * Math.PI * 6.4 * tau + 0.7 * Math.Sin(2 * Math.PI * 1.7 * tau);
                double amp = amps[Math.Min((int)(phase / Math.PI), amps.Length - 1)];
                shakeRot = 0.34 * env * amp * Math.Sin(phase);
                shakeX = 6 * D * env * amp * Math.Sin(phase + 1.1);
                shakeY = 2.6 * D * env * Math.Sin(2 * phase + 0.4);
            }
            double vx = (pos.X - prev.X) / dt / D, vy = (pos.Y - prev.Y) / dt / D;
            prev = pos;
            double speed = M.Hypot(vx, vy);
            lean.to = M.Clamp(vx * 0.00035, -0.3, 0.3);
            squash.to = -Math.Min(speed * 0.00018, 0.16);
            swing.to = M.Clamp(-vx * 0.0011, -0.5, 0.5) - shakeRot * 1.3;
            bend.to = M.Clamp(-vx * 0.022, -14, 14) - shakeRot * 34 + 1.6 * Math.Sin(t * 0.9);
            bend2.to = M.Clamp(vx * 0.008, -6, 6) + shakeRot * 12;
            hover.to = steps.Count == 0 ? 1 : 0;
            double want = M.Clamp(speed / 500 + Math.Abs(shakeRot) * 3, 0, 1.5);
            act += (want - act) * Math.Min(1, dt * 7);
            flutter += dt * (0.7 + act * 7);
            roll.Step(dt); scale.Step(dt); squash.Step(dt); lean.Step(dt);
            swing.Step(dt); bend.Step(dt); bend2.Step(dt); alpha.Step(dt); hover.Step(dt);
            tilt.Step(dt); stretch.Step(dt);
            UpdateGlyphs(dt);
            if (gesture != null && t - gestureT >= gesture.dur) gesture = null;
            if (pouchT.HasValue && t - pouchT.Value > 1.9) pouchT = null;
            if (fieldOut.HasValue && t - fieldOut.Value >= 0.35) { field = null; fieldOut = null; }
            if (cutOut.HasValue && t - cutOut.Value >= 0.3) { cut = null; cutOut = null; }
        }

        /// The screen box that holds all that is drawn now (for the overlay window).
        public R Extent()
        {
            double x0 = double.MaxValue, y0 = double.MaxValue, x1 = double.MinValue, y1 = double.MinValue;
            Action<double, double, double, double> add = (x, y, w, h) =>
            {
                x0 = Math.Min(x0, x); y0 = Math.Min(y0, y); x1 = Math.Max(x1, x + w); y1 = Math.Max(y1, y + h);
            };
            if (alpha.x > 0.01)
            {
                double reach = (Math.Max(80, 36 + Math.Max(0, stretch.x)) + 16) * Z * 1.4 + 14 * D;
                add(pos.X - reach, pos.Y - reach, 2 * reach, 2 * reach);
            }
            bool loose = load == Load.Source || load == Load.Swallow || load == Load.Gather;
            if (loose || load == Load.Pour)
                foreach (Glyph gl in glyphs)
                    if (loose || gl.free) add(gl.p.X - 14 * Z, gl.p.Y - 14 * Z, 28 * Z, 28 * Z);
            if (cut.HasValue) { R c = cut.Value.Inset(-34 * D, -34 * D); add(c.X, c.Y, c.W, c.H); }
            if (field.HasValue) { R c = field.Value.Inset(-34 * D, -34 * D); add(c.X, c.Y, c.W, c.H); }
            if (pouchT.HasValue) add(home.X - 130 * Z, home.Y - 90 * Z, 240 * Z, 270 * Z);
            if (trashT.HasValue) add(home.X - 80 * Z, home.Y - 10 * Z, 160 * Z, 160 * Z);
            if (x0 > x1) return new R(home.X, home.Y, 1, 1);
            return new R(x0, y0, x1 - x0, y1 - y0);
        }

        // ---- drawing (origin top left, y down)

        /// One character: dark, with a white edge so that it shows on each background.
        void DrawGlyph(G g, Glyph gl, double size, bool halo, bool fill)
        {
            if (gl.alpha <= 0.01 || gl.scale <= 0.01) return;
            g.Save();
            g.Translate(gl.p.X, gl.p.Y); g.Rotate(gl.rot); g.Scale(size * gl.scale, size * gl.scale);
            g.alpha *= gl.alpha;
            if (halo) g.Stroke(gl.outline, g.C(255, 255, 255), 0.18 * 6.8, true);
            if (fill) g.Fill(gl.outline, g.C(24, 26, 36));
            g.Restore();
        }

        class Film
        {
            public List<P> left = new List<P>(), right = new List<P>();
            public GraphicsPath path = new GraphicsPath();
        }

        /// The outline of the film, from `top` down over `len`. It is a loose bag, not a tube: it falls
        /// in round the shaft of the key, its edges have wrinkles that move, and all of it flops.
        /// `tube` = an open piece with no tip (the part that is not yet through the rim in a flip).
        Film MakeFilm(double len, double top, bool tube, bool keyed)
        {
            double limp = keyed ? 1 : 1.5;
            double thin = thinNow;
            double b1 = M.Clamp(bend.x, -16, 16) * limp, b2 = M.Clamp(bend2.x, -8, 8) * limp;
            double sw = Math.Sin(M.Clamp(swing.x, -0.22, 0.22));
            double fl = flutter, loose = 0.8 + act * 0.8;
            Func<double, double> bas = s =>
            {
                if (tube) return 9.4;
                if (s < 6) return 3.4 * Math.Sqrt(Math.Min(1, (s + 0.3) / 3.2));
                double rd = keyed ? 9.9 : 8.6;
                if (s < 17) { double k = (s - 6) / 11; return 3.4 + (rd - 3.4) * Math.Sqrt(1 - (1 - k) * (1 - k)); }
                if (!keyed) return rd;
                return rd + 1.3 * M.SS(22, 32, s) * M.SS(len, len - 8, s);      // the load makes a belly
            };
            Func<double, double> mid = s =>
            {
                double k = Math.Min((len - s) / 53, 1);
                double m = b1 * k * k + b2 * Math.Sin(Math.PI * k) * 0.8;
                if (keyed && !tube) m += sw * (s - 20.5) * 0.5 * M.SS(14, 24, s) * M.SS(len, len - 3, s);
                return m;
            };
            Func<double, double, double> wrinkle = (s, side) =>
            {
                double slack = M.SS(8, 22, tube ? s + 16 : s) * M.SS(len, len - 5, s) * loose;
                double a = Math.Sin(s * 0.30 + side * 1.9 + fl) * 1.15;
                double b = Math.Sin(s * 0.62 + side * 0.7 - fl * 1.3) * 0.4;
                return slack * (a + b);
            };
            Film f = new Film();
            double q0 = 0;
            while (true)
            {
                double q = Math.Min(q0, len), m = mid(q), h = bas(q) * (1 + (thin - 1) * M.SS(6, 17, tube ? 17 : q));
                f.left.Add(new P(m - h - wrinkle(q, -1), top + q));
                f.right.Add(new P(m + h + wrinkle(q, 1), top + q));
                if (q0 >= len) break;
                q0 += 0.5;
            }
            if (tube) f.path.AddLine(G.Pt(f.left[0]), G.Pt(f.right[0]));
            else G.AddQuad(f.path, f.left[0], new P((f.left[0].X + f.right[0].X) / 2, top - 1.4), f.right[0]);
            PointF[] side2 = new PointF[f.right.Count + f.left.Count];
            for (int i = 0; i < f.right.Count; i++) side2[i] = G.Pt(f.right[i]);
            for (int i = 0; i < f.left.Count; i++) side2[f.right.Count + i] = G.Pt(f.left[f.left.Count - 1 - i]);
            f.path.AddLines(side2);
            f.path.CloseFigure();
            return f;
        }

        /// A path along one edge, a little inside it.
        static GraphicsPath Along(List<P> pts, double from, double to, double inset)
        {
            int a = (int)(from * 2), b = Math.Min((int)(to * 2), pts.Count - 1);
            if (b - a < 4) return null;
            PointF[] arr = new PointF[b - a + 1];
            for (int i = a; i <= b; i++) arr[i - a] = G.Pt(pts[i].X + inset, pts[i].Y);
            GraphicsPath p = new GraphicsPath();
            p.AddLines(arr);
            return p;
        }

        static void Fold(G g, P a, P c, P b)
        {
            double[] dys = { 0, 0.9 };
            Color[] cols = { g.C(104, 80, 50, 0.26), g.C(255, 255, 255, 0.42) };
            for (int k = 0; k < 2; k++)
            {
                double dy = dys[k];
                using (GraphicsPath p = G.Quad(new P(a.X, a.Y + dy), new P(c.X, c.Y + dy), new P(b.X, b.Y + dy)))
                    g.Stroke(p, cols[k], 0.7, true);
            }
        }

        /// Thin soft plastic: a milky film, bright and dark edges, broken highlights that follow the folds.
        void DrawFilm(G g, Film f, double len, double top, bool tube, bool keyed)
        {
            double x0 = double.MaxValue, x1 = double.MinValue;
            foreach (P q in f.left) { x0 = Math.Min(x0, q.X); x1 = Math.Max(x1, q.X); }
            foreach (P q in f.right) { x0 = Math.Min(x0, q.X); x1 = Math.Max(x1, q.X); }
            if (x1 - x0 < 0.01) { x0 = -10; x1 = 10; }

            g.Save();
            g.Shadow(f.path, 0, 6, 11, g.C(0, 0, 0, 0.28 * 0.24));
            g.Fill(f.path, g.C(255, 242, 214, 0.24));
            g.Restore();

            g.Save();
            g.Clip(f.path);
            g.FillLinear(f.path, x0, 0, x1, 0, new double[] { 0, 0.16, 0.5, 0.84, 1 },
                new Color[] { g.C(255, 255, 255, 0.62), g.C(255, 250, 236, 0.20), g.C(255, 244, 220, 0.03), g.C(196, 168, 128, 0.20), g.C(120, 92, 58, 0.50) });
            if (!tube)
                g.FillLinear(f.path, 0, top, 0, top + 20, new double[] { 0, 1 }, new Color[] { g.C(255, 240, 205, 0.42), g.C(255, 240, 205, 0) });
            double o = tube ? 0 : 12;
            double[][] spans = { new double[] { o + 1, o + 13 }, new double[] { o + 18, Math.Min(o + 32, len - 5) } };
            foreach (double[] sp in spans)
            {
                GraphicsPath p = Along(f.left, sp[0], sp[1], 2.7);
                if (p == null) continue;
                g.Glow(p, 1.9, 1.8, g.C(255, 255, 255, 0.85), true);
                g.Stroke(p, g.C(255, 255, 255, 0.86), 1.9, true);
                p.Dispose();
            }
            GraphicsPath rp = Along(f.right, o + 6, Math.Min(o + 20, len - 6), -2.4);
            if (rp != null) { g.Stroke(rp, g.C(255, 255, 255, 0.32), 1, true); rp.Dispose(); }
            if (!tube) g.FillEllipse(f.left[0].X + 0.9, top + 1.4, 1.6, 3, g.C(255, 255, 255, 0.85));
            // folds where the film falls in round the shaft
            if (keyed && !tube && len > 44)
            {
                P l1 = f.left[54], r1 = f.right[62], l2 = f.left[78], r2 = f.right[50];
                Fold(g, l1, new P(l1.X + 5, l1.Y + 1), new P(l1.X + 7.5, l1.Y + 8));
                Fold(g, r1, new P(r1.X - 5, r1.Y + 2), new P(r1.X - 8, r1.Y + 9));
                Fold(g, l2, new P(l2.X + 4, l2.Y - 1), new P(l2.X + 6, l2.Y - 7));
                Fold(g, r2, new P(r2.X - 3, r2.Y + 1), new P(r2.X - 4.5, r2.Y + 6));
            }
            g.Stroke(f.path, g.C(255, 255, 255, 0.5), 1.6, true);
            g.Restore();
            g.Stroke(f.path, g.C(104, 80, 50, 0.42), 0.8, false);
        }

        /// The rolled rim: thick when the film is rolled up, thin when it is rolled out.
        void DrawRim(G g, double cy, double rl)
        {
            double th = 4.4 - 2.3 * rl, rw = 12.6 * (0.35 + 0.65 * thinNow);
            using (GraphicsPath rim = G.RoundRect(-rw, cy - th, rw * 2, th * 2, th))
            {
                g.Save();
                g.Shadow(rim, 0, 2, 4, g.C(0, 0, 0, 0.28 * 0.9));
                g.Fill(rim, g.C(244, 226, 190, 0.9));
                g.Restore();
                g.FillLinear(rim, 0, cy - th, 0, cy + th, new double[] { 0, 0.45, 1 },
                    new Color[] { g.C(255, 252, 240, 0.95), g.C(240, 220, 182, 0.6), g.C(150, 118, 76, 0.8) });
                g.Stroke(rim, g.C(104, 80, 50, 0.5), 0.8, false);
            }
            using (GraphicsPath ln = G.Line(-rw * 0.62, cy - th * 0.38, -rw * 0.12, cy - th * 0.38))
                g.Stroke(ln, g.C(255, 255, 255, 0.9), Math.Max(0.9, th * 0.38), true);
        }

        void DrawCondom(G g)
        {
            const double top = -34;
            Action contents = () =>
            {
                if (load != Load.Bag && load != Load.Pour) return;
                foreach (Glyph gl in glyphs) if (!gl.free) DrawGlyph(g, gl, 1, true, false);
                foreach (Glyph gl in glyphs) if (!gl.free) DrawGlyph(g, gl, 1, false, true);
            };
            if (evert < 0.01)
            {
                double extra = Math.Max(stretch.x, -12);
                thinNow = Math.Max(0.5, 1 / Math.Sqrt(1 + Math.Max(extra, 0) / 53));
                double rl = M.Clamp(roll.x, 0, 1.04), len = 17 + 36 * rl + extra * rl;
                bool keyed = load == Load.Bag || load == Load.Gather;
                contents();
                Film f = MakeFilm(len, top, false, keyed);
                DrawFilm(g, f, len, top, false, keyed);
                f.path.Dispose();
                DrawRim(g, top + len, rl);
                thinNow = 1;
                return;
            }
            // The flip. The tip goes down through the rim. `high` is the film that is still above the rim;
            // the part that went through is the same shape upside down, from the fold to the tip.
            const double full = 53, rimY = top + full;
            double through = evert * 2 * full, high = full - through / 2, inner = through / 2;
            g.Save();
            g.Translate(0, rimY - high); g.Scale(0.87, -1);
            Film fi = MakeFilm(inner, -inner, false, false);
            DrawFilm(g, fi, inner, -inner, false, false);
            fi.path.Dispose();
            g.Restore();
            contents();
            if (high > 1.5)
            {
                Film ft = MakeFilm(high, rimY - high, true, false);
                DrawFilm(g, ft, high, rimY - high, true, false);
                ft.path.Dispose();
                using (GraphicsPath lip = G.RoundRect(-9.9, rimY - high - 1.3, 19.8, 2.6, 1.3))
                {
                    g.Fill(lip, g.C(250, 238, 212, 0.85));
                    g.Stroke(lip, g.C(104, 80, 50, 0.4), 0.7, false);
                }
            }
            DrawRim(g, rimY, 1);
        }

        /// The cut: a dashed line runs round the source like a pair of scissors goes round it.
        void DrawCut(G g)
        {
            if (!cut.HasValue) return;
            R box = cut.Value.Inset(-4 * D, -4 * D);
            double fade = cutOut.HasValue ? 1 - M.Clamp((t - cutOut.Value) / 0.3, 0, 1) : 1;
            double total = 2 * (box.W + box.H);
            double left = total * M.FlightEase(M.Clamp((t - cutT) / 0.42, 0, 1));
            P[] corners = { new P(box.MinX, box.MinY), new P(box.MaxX, box.MinY), new P(box.MaxX, box.MaxY), new P(box.MinX, box.MaxY), new P(box.MinX, box.MinY) };
            List<PointF> pts = new List<PointF>();
            pts.Add(G.Pt(corners[0]));
            P head = corners[0], dir = new P(1, 0);
            for (int i = 1; i < corners.Length && left > 0; i++)
            {
                P a = corners[i - 1], b = corners[i];
                double d = M.Hypot(b.X - a.X, b.Y - a.Y);
                if (d < 1e-6) continue;
                double k = Math.Min(left / d, 1);
                head = new P(a.X + (b.X - a.X) * k, a.Y + (b.Y - a.Y) * k);
                dir = new P((b.X - a.X) / d, (b.Y - a.Y) / d);
                pts.Add(G.Pt(head)); left -= d;
            }
            if (pts.Count > 1)
            {
                using (GraphicsPath path = new GraphicsPath())
                {
                    path.AddLines(pts.ToArray());
                    g.StrokeDash(path, g.C(20, 22, 30, 0.6 * fade), 3 * D, 5 * D, 3.5 * D);
                    g.StrokeDash(path, g.C(255, 255, 255, fade), 1.5 * D, 5 * D, 3.5 * D);
                }
            }
            // the scissors at the head of the cut: two blades that open and shut
            if (t - cutT < 0.42)
            {
                double snip = 0.42 * Math.Abs(Math.Sin(t * 34));
                g.Save();
                g.Translate(head.X, head.Y); g.Rotate(Math.Atan2(dir.Y, dir.X)); g.Scale(D, D);
                foreach (double sgn in new double[] { -1, 1 })
                {
                    g.Save(); g.Rotate(sgn * snip);
                    using (GraphicsPath blade = G.Line(-9, 0, 9, 0))
                    {
                        g.Stroke(blade, g.C(20, 22, 30, 0.7), 4.4, true);
                        g.Stroke(blade, g.C(236, 240, 246), 2.4, true);
                    }
                    g.FillEllipse(-16.5, sgn * 3.5 - 4.5, 9, 9, g.C(20, 22, 30, 0.7));
                    g.FillEllipse(-15.5, sgn * 3.5 - 3.5, 7, 7, g.C(226, 60, 76));
                    g.ClearEllipse(-13.5, sgn * 3.5 - 1.5, 3, 3);
                    g.Restore();
                }
                g.Restore();
            }
        }

        static void Band(G g, double x, double y, double w, double h, double rad)
        {
            using (GraphicsPath p = G.RoundRect(x, y, w, h, rad))
            {
                g.FillLinear(p, 0, y, 0, y + h, new double[] { 0, 0.5, 1 }, new Color[] { g.C(240, 244, 250), g.C(170, 179, 198), g.C(96, 106, 128) });
                g.Stroke(p, g.C(52, 58, 76, 0.75), 0.8, false);
            }
        }

        static GraphicsPath binBody;
        static void TrashFront(G g, double lid)
        {
            if (binBody == null)
            {
                binBody = new GraphicsPath();
                binBody.AddLine(-17f, -42f, 17f, -42f);
                binBody.AddLine(17f, -42f, 13.5f, -2f);
                G.AddQuad(binBody, new P(13.5, -2), new P(0, 2), new P(-13.5, -2));
                binBody.CloseFigure();
            }
            g.Save();
            g.Shadow(binBody, 0, 5, 9, g.C(0, 0, 0, 0.35));
            g.Fill(binBody, g.C(150, 160, 178));
            g.Restore();
            g.Save();
            g.Clip(binBody);
            g.FillLinear(binBody, -17, 0, 17, 0, new double[] { 0, 0.2, 0.42, 0.8, 1 },
                new Color[] { g.C(132, 142, 162), g.C(228, 233, 242), g.C(170, 179, 198), g.C(112, 122, 144), g.C(78, 86, 106) });
            for (int i = -2; i <= 2; i++)
            {
                double xt = i * 6.2, xb = i * 4.9;
                using (GraphicsPath a = G.Line(xt, -38, xb, -4)) g.Stroke(a, g.C(60, 68, 88, 0.45), 0.9, false);
                using (GraphicsPath b = G.Line(xt - 1, -38, xb - 1, -4)) g.Stroke(b, g.C(255, 255, 255, 0.5), 0.7, false);
            }
            g.Restore();
            g.Stroke(binBody, g.C(52, 58, 76, 0.75), 0.8, false);
            Band(g, -18.5, -45, 37, 4.6, 2.3);
            // the lid turns on a hinge at the right
            g.Save();
            g.Translate(18.5, -45); g.Rotate(lid); g.Translate(-18.5, 45);
            Band(g, -4.5, -53.5, 9, 4, 2);
            Band(g, -19.5, -50.5, 39, 5.6, 2.8);
            g.Restore();
        }

        /// The bin: a metal can with ribs and a lid on a hinge. `front` = the part that hides what is in it.
        void DrawTrash(G g, bool front)
        {
            if (!trashT.HasValue) return;
            double tau = t - trashT.Value;
            double grow = M.OpenEase(M.Clamp(tau / 0.25, 0, 1));
            double lid = 1.25 * M.FlightEase(M.Clamp((tau - 0.12) / 0.3, 0, 1));
            double bounce = 0, fade = 1;
            if (trashShut.HasValue)
            {
                double a = t - trashShut.Value;
                lid = 1.25 * (1 - M.Clamp(a / 0.13, 0, 1));
                if (a > 0.13) bounce = 0.09 * Math.Exp(-9 * (a - 0.13)) * Math.Cos(34 * (a - 0.13));
                fade = 1 - M.Clamp((a - 0.6) / 0.3, 0, 1);
            }
            if (grow < 0.001) return;
            g.Save();
            g.Translate(home.X, home.Y + 122 * Z);       // the bottom of the bin
            g.Scale(Z * grow * (1 + bounce), Z * grow * (1 - bounce));
            if (!front)
            {
                // the dark hole
                g.alpha *= fade;
                g.FillEllipse(-16.5, -46, 33, 7, g.C(16, 18, 24, 0.95));
                g.Restore();
                return;
            }
            double l = lid;
            g.Layer(fade, -60, -110, 120, 125, s => TrashFront(s, l));
            g.Restore();
        }

        static GraphicsPath pouchShape;
        /// The pouch outline, 46 x 46 with its middle at the origin, with crimped ends.
        static GraphicsPath PouchShape()
        {
            if (pouchShape != null) return pouchShape;
            const double w = 23; const int n = 12; double st = 2 * w / n;
            List<PointF> pts = new List<PointF>();
            pts.Add(G.Pt(-w, -w));
            for (int i = 0; i < n; i++) { double x = -w + i * st; pts.Add(G.Pt(x + st / 2, -w - 2.2)); pts.Add(G.Pt(x + st, -w)); }
            pts.Add(G.Pt(w, w));
            for (int i = 0; i < n; i++) { double x = w - i * st; pts.Add(G.Pt(x - st / 2, w + 2.2)); pts.Add(G.Pt(x - st, w)); }
            pouchShape = G.Polygon(pts.ToArray());
            return pouchShape;
        }

        /// The whole pouch: red foil, crimped ends, seal lines.
        static void PouchArt(G g)
        {
            const double w = 23;
            GraphicsPath p = PouchShape();
            g.Save();
            g.Shadow(p, 0, 5, 9, g.C(0, 0, 0, 0.32));
            g.Fill(p, g.C(190, 30, 48));
            g.Restore();
            g.Save();
            g.Clip(p);
            g.FillLinear(p, -w, -w, w, w, new double[] { 0, 0.25, 0.45, 0.6, 0.8, 1 },
                new Color[] { g.C(226, 52, 70), g.C(150, 18, 36), g.C(240, 92, 104), g.C(168, 24, 44), g.C(220, 50, 68), g.C(122, 12, 30) });
            // crimp lines on the two sealed ends
            using (GraphicsPath cr = new GraphicsPath())
            {
                for (double x = -w + 1; x < w; x += 2)
                {
                    foreach (double y in new double[] { -w, w - 5 }) { cr.StartFigure(); cr.AddLine(G.F(x), G.F(y), G.F(x), G.F(y + 5)); }
                }
                g.Stroke(cr, g.C(84, 6, 18, 0.34), 0.5, false);
            }
            // seal lines: a dark line and a light line
            double[] dxs = { 0.5, -0.5 };
            Color[] cols = { g.C(90, 8, 22, 0.5), g.C(255, 176, 184, 0.6) };
            for (int k = 0; k < 2; k++)
            {
                using (GraphicsPath sl = new GraphicsPath())
                {
                    sl.StartFigure(); sl.AddLine(G.F(-w), G.F(-w + 5 + dxs[k]), G.F(w), G.F(-w + 5 + dxs[k]));
                    sl.StartFigure(); sl.AddLine(G.F(-w), G.F(w - 5 + dxs[k]), G.F(w), G.F(w - 5 + dxs[k]));
                    g.Stroke(sl, cols[k], 0.7, false);
                }
            }
            // one hard strip of light across the foil
            using (GraphicsPath shine = G.Polygon(new PointF[] { G.Pt(-w, 6), G.Pt(4, -w - 3), G.Pt(12, -w - 3), G.Pt(-w, 15) }))
                g.Fill(shine, g.C(255, 255, 255, 0.26));
            g.Restore();
            g.Stroke(p, g.C(78, 6, 18, 0.7), 0.8, false);
        }

        static readonly double[] jag = { 0, -1.0, 0.7, -0.6, 1.1, -0.5, 0.8, -1.1, 0.4, -0.8, 1.0, -0.4, 0 };
        static PointF[] tearPts;
        static PointF[] Tear()
        {
            if (tearPts != null) return tearPts;
            const double w = 23;
            P a = new P(-w - 1, -4), b = new P(w + 1, -17);
            tearPts = new PointF[13];
            for (int i = 0; i <= 12; i++)
            {
                double k = i / 12.0;
                tearPts[i] = G.Pt(a.X + (b.X - a.X) * k, a.Y + (b.Y - a.Y) * k + jag[i]);
            }
            return tearPts;
        }

        /// One piece of the pouch: above or below the tear, between x0 and x1.
        static void Piece(G g, bool top, double x0, double x1, double lit, double edgeTo, bool shadow)
        {
            if (x1 - x0 <= 0.2) return;
            const double w = 23;
            PointF[] tear = Tear();
            PointF[] cpts = new PointF[tear.Length + 2];
            Array.Copy(tear, cpts, tear.Length);
            cpts[tear.Length] = G.Pt(w + 3, top ? -40 : 40);
            cpts[tear.Length + 1] = G.Pt(-w - 3, top ? -40 : 40);
            using (GraphicsPath c = G.Polygon(cpts))
            {
                // the piece casts a soft shadow (offset 2, 5 and blur 7 device pixels, as on the Mac)
                if (shadow) g.Shadow(PouchShape(), 2, 5, 7, g.C(0, 0, 0, 0.4), new RectangleF(G.F(x0), -60f, G.F(x1 - x0), 120f), c);
                g.Save();
                g.ClipRect(x0, -60, x1 - x0, 120);
                g.Clip(c);
                PouchArt(g);
                if (lit > 0) g.Fill(PouchShape(), g.C(255, 255, 255, lit));
                g.ClipRect(-60, -60, 60 + edgeTo, 120);
                // the foil is silver inside: a thin light line shows on the torn edge
                using (GraphicsPath edge = new GraphicsPath())
                {
                    edge.AddLines(tear);
                    using (Pen pen = new Pen(g.C(246, 238, 238, 0.95), 1.1f)) { pen.LineJoin = LineJoin.Round; g.g.DrawPath(pen, edge); }
                }
                g.Restore();
            }
        }

        /// The pouch comes. A tear runs across it on a slant, from the left edge up to the right. The part
        /// that is already free folds toward the viewer. At the end the strip snaps off: three short
        /// lines mark the snap. Then the condom comes out and the pouch falls.
        void DrawPouch(G g)
        {
            if (!pouchT.HasValue) return;
            double tau = t - pouchT.Value;
            const double w = 23;
            double grow = M.OpenEase(M.Clamp(tau / 0.22, 0, 1));
            if (grow < 0.001) return;
            double ripU = M.Clamp((tau - 0.3) / 0.55, 0, 1);
            double rip = ripU * ripU * (0.4 + 0.6 * ripU);        // slow start, fast end, like a real tear
            double away = Math.Max(0, tau - 0.85), fall = Math.Max(0, tau - 1.3);
            P a = new P(-w - 1, -4), b = new P(w + 1, -17);
            P front = new P(a.X + (b.X - a.X) * rip, a.Y + (b.Y - a.Y) * rip);
            double slant = Math.Atan2(b.Y - a.Y, b.X - a.X);
            g.Save();
            g.Translate(home.X, home.Y); g.Scale(Z * grow, Z * grow);
            double tug = rip > 0 && rip < 1 ? Math.Sin(tau * 52) * 0.035 * rip : 0;
            double kick = away > 0 ? 0.13 * Math.Exp(-9 * away) * Math.Sin(38 * away) : 0;
            // the body of the pouch
            if (fall < 0.5)
            {
                g.Save();
                g.Translate(-30 * fall, 330 * fall * fall); g.Rotate(-1.1 * fall + tug + kick);
                double edge = away > 0 ? 40 : front.X;
                g.Layer(1 - fall / 0.5, -60, -60, 120, 120, s => Piece(s, false, -40, 40, 0, edge, false));
                g.Restore();
            }
            if (away <= 0)
            {
                // the strip: the part right of the tear front is still on the pouch
                g.Save(); g.Rotate(tug);
                Piece(g, true, front.X, 40, 0, -60, false);
                g.Restore();
            }
            if (away < 0.38 && rip > 0)
            {
                // the free part folds toward the viewer: shorter along the tear, larger, it hangs down in front
                double fore = 1 - 0.5 * rip, droop = -0.55 * rip, near = 1 + 0.10 * rip + 1.3 * away;
                g.Save();
                g.Translate(front.X - 26 * away, front.Y + 30 * away + 260 * away * away);
                g.Rotate(droop - 3.2 * away + tug);
                g.Scale(near, near);
                g.Rotate(slant); g.Scale(fore, 1); g.Rotate(-slant);
                g.Translate(-front.X, -front.Y);
                double x1 = away > 0 ? 40 : front.X, lit = 0.16 * rip;
                g.Layer(1 - away / 0.38, -60, -60, 120, 120, s => Piece(s, true, -40, x1, lit, 40, true));
                g.Restore();
            }
            // the snap: three short lines at the place where the last piece lets go
            if (away > 0 && away < 0.22)
            {
                double u = away / 0.22;
                double[] wds = { 3, 1.6 };
                Color[] cols = { g.C(30, 31, 36, 0.55 * (1 - u)), g.C(255, 255, 255, 1 - u) };
                for (int k = 0; k < 2; k++)
                {
                    using (GraphicsPath lines = new GraphicsPath())
                    {
                        for (int i = -1; i <= 1; i++)
                        {
                            double ang = slant + i * 0.6, r0 = 4 + 7 * u;
                            lines.StartFigure();
                            lines.AddLine(G.Pt(b.X + Math.Cos(ang) * r0, b.Y + Math.Sin(ang) * r0),
                                          G.Pt(b.X + Math.Cos(ang) * (r0 + 7), b.Y + Math.Sin(ang) * (r0 + 7)));
                        }
                        g.Stroke(lines, cols[k], wds[k], true);
                    }
                }
            }
            g.Restore();
        }

        public void Draw(G g)
        {
            // the field lights up
            if (field.HasValue)
            {
                R r = field.Value;
                double fadeIn = M.Clamp((t - fieldT) / 0.2, 0, 1);
                double fadeOut = fieldOut.HasValue ? 1 - M.Clamp((t - fieldOut.Value) / 0.35, 0, 1) : 1;
                double a = fadeIn * fadeOut;
                double cr = fieldDone ? 84 : 255, cg = 214, cb = fieldDone ? 140 : 120;
                R box = r.Inset(-3 * D, -3 * D);
                double rad = Math.Min(9 * D, box.H / 2);
                using (GraphicsPath path = G.RoundRect(box.X, box.Y, box.W, box.H, rad))
                {
                    g.Glow(path, 2 * D, 10, g.C(cr, cg, cb, 0.95 * a), false);
                    g.Stroke(path, g.C(cr, cg, cb, 0.95 * a), 2 * D, false);
                    g.Stroke(path, g.C(255, 255, 255, 0.55 * a), 0.8 * D, false);
                }
            }
            DrawCut(g);
            DrawTrash(g, false);
            // characters that are not in the film
            if (load == Load.Source || load == Load.Swallow || load == Load.Gather)
                foreach (Glyph gl in glyphs) DrawGlyph(g, gl, Z * 1.2, true, true);
            if (load == Load.Pour)
                foreach (Glyph gl in glyphs) if (gl.free) DrawGlyph(g, gl, Z * 1.2, true, true);
            // the condom, with the characters in it
            double shown = M.Clamp(alpha.x, 0, 1);
            if (shown > 0.01)
            {
                double gs = 0, gq = 0;
                if (gesture != null)
                {
                    double u = (t - gestureT) / gesture.dur;
                    gs = gesture.Value(u, "scale"); gq = gesture.Value(u, "squash");
                }
                double s = Z * (scale.x + gs) * (1 + 0.012 * Math.Sin(t * 1.5)) * (0.86 + 0.14 * shown);
                double q = M.Clamp(squash.x + gq, -0.25, 0.25);
                g.Save();
                if (clipY.HasValue) g.ClipRect(-100000, -100000, 200000, clipY.Value + 100000);
                g.Translate(pos.X + shakeX, pos.Y + shakeY + Math.Sin(t * 1.35) * 2.6 * D * hover.x);
                g.Rotate(lean.x + shakeRot + spin + tilt.x);
                g.Scale(s * (1 + q), s * (1 - q));
                double extra = Math.Max(0, stretch.x);
                g.Layer(shown, -50, -50, 100, Math.Max(140, 80 + extra), DrawCondom);
                g.Restore();
            }
            DrawPouch(g);
            DrawTrash(g, true);
        }
    }

    // ------------------------------------------------------------ Win32

    [StructLayout(LayoutKind.Sequential)] struct POINT { public int X, Y; public POINT(int x, int y) { X = x; Y = y; } }
    [StructLayout(LayoutKind.Sequential)] struct SIZE { public int CX, CY; }
    [StructLayout(LayoutKind.Sequential)] struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential, Pack = 1)] struct BLENDFUNCTION { public byte BlendOp, BlendFlags, SourceConstantAlpha, AlphaFormat; }
    [StructLayout(LayoutKind.Sequential)]
    struct BITMAPINFOHEADER
    {
        public uint biSize; public int biWidth, biHeight; public ushort biPlanes, biBitCount;
        public uint biCompression, biSizeImage; public int biXPelsPerMeter, biYPelsPerMeter; public uint biClrUsed, biClrImportant;
    }
    [StructLayout(LayoutKind.Sequential)] struct MOUSEINPUT { public int dx, dy; public uint mouseData, dwFlags, time; public IntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Sequential)] struct KEYBDINPUT { public ushort wVk, wScan; public uint dwFlags, time; public IntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Explicit)] struct InputUnion { [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; }
    [StructLayout(LayoutKind.Sequential)] struct INPUT { public uint type; public InputUnion u; }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct PROCESSENTRY32
    {
        public uint dwSize, cntUsage, th32ProcessID; public IntPtr th32DefaultHeapID; public uint th32ModuleID, cntThreads, th32ParentProcessID;
        public int pcPriClassBase; public uint dwFlags; [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string szExeFile;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct UNICODE_STRING
    {
        public ushort Length, MaximumLength;
        public IntPtr Buffer;
    }

    static class Native
    {
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
        [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
        [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
        [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
        [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
        [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
        [DllImport("user32.dll", SetLastError = true)] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
        [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
        public delegate bool EnumProc(IntPtr h, IntPtr l);
        [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, IntPtr l);
        [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
        [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
        [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int attr, out int v, int size);
        [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool UpdateLayeredWindow(IntPtr hwnd, IntPtr hdcDst, ref POINT pptDst, ref SIZE psize, IntPtr hdcSrc, ref POINT pptSrc, int crKey, ref BLENDFUNCTION pblend, int flags);
        [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr v);
        [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
        [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr h);
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
        [DllImport("shcore.dll")] static extern int SetProcessDpiAwareness(int v);
        [DllImport("shcore.dll")] static extern int GetDpiForMonitor(IntPtr mon, int type, out uint dx, out uint dy);
        [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(POINT pt, uint flags);
        [DllImport("gdi32.dll")] public static extern IntPtr CreateCompatibleDC(IntPtr hdc);
        [DllImport("gdi32.dll")] public static extern IntPtr SelectObject(IntPtr hdc, IntPtr obj);
        [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr obj);
        [DllImport("gdi32.dll")] public static extern IntPtr CreateDIBSection(IntPtr hdc, ref BITMAPINFOHEADER bmi, uint usage, out IntPtr bits, IntPtr section, uint offset);
        [DllImport("gdi32.dll")] public static extern bool GdiFlush();
        [DllImport("winmm.dll")] public static extern uint timeBeginPeriod(uint ms);
        [DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int n);
        [DllImport("kernel32.dll")] public static extern bool AttachConsole(int pid);
        [DllImport("kernel32.dll", SetLastError = true)] public static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] public static extern bool Process32FirstW(IntPtr snap, ref PROCESSENTRY32 e);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] public static extern bool Process32NextW(IntPtr snap, ref PROCESSENTRY32 e);
        [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
        [DllImport("kernel32.dll")] public static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
        [DllImport("kernel32.dll")] public static extern bool GetProcessTimes(IntPtr h, out long c, out long e, out long k, out long u);
        [DllImport("ntdll.dll")] public static extern int NtQueryInformationProcess(IntPtr h, int cls, IntPtr buf, uint len, out uint need);

        /// Screen pixels everywhere: UI Automation gives physical pixels to a per-monitor-aware process.
        public static void MakeDpiAware()
        {
            try { if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return; } catch (Exception) { }
            try { if (SetProcessDpiAwareness(2) == 0) return; } catch (Exception) { }
            try { SetProcessDPIAware(); } catch (Exception) { }
        }
        public static double PrimaryDpi()
        {
            try
            {
                IntPtr mon = MonitorFromPoint(new POINT(0, 0), 1);
                uint dx, dy;
                if (GetDpiForMonitor(mon, 0, out dx, out dy) == 0 && dx > 0) return dx;
            }
            catch (Exception) { }
            using (Graphics g = Graphics.FromHwnd(IntPtr.Zero)) return g.DpiX;
        }
        /// The DPI of the monitor of a window (96 = 100 percent).
        public static double DpiOf(IntPtr h)
        {
            try { uint d = GetDpiForWindow(h); if (d > 0) return d; } catch (Exception) { }
            return PrimaryDpi();
        }
        /// Bring a window to the front. A tap on Alt lets a process that was started in the background take the foreground.
        public static void ForceFront(IntPtr h)
        {
            try { SendKey(0x12, false); SendKey(0x12, true); SetForegroundWindow(h); } catch (Exception) { }
        }
        public static System.Windows.Rect Desktop()
        {
            return new System.Windows.Rect(GetSystemMetrics(76), GetSystemMetrics(77), GetSystemMetrics(78), GetSystemMetrics(79));
        }
        static INPUT Key(ushort vk, bool up)
        {
            INPUT i = new INPUT();
            i.type = 1;
            i.u.ki.wVk = vk;
            i.u.ki.dwFlags = up ? 2u : 0u;
            return i;
        }
        public static void SendKey(ushort vk, bool up) { Native.SendInput(1, new INPUT[] { Key(vk, up) }, Marshal.SizeOf(typeof(INPUT))); }
        public static void SendMouse(uint flags)
        {
            INPUT i = new INPUT();
            i.type = 0;
            i.u.mi.dwFlags = flags;
            Native.SendInput(1, new INPUT[] { i }, Marshal.SizeOf(typeof(INPUT)));
        }
    }

    // ------------------------------------------------------------ stdout

    static class Out
    {
        static Stream stdout;
        /// A console window runs the command: attach to it, so that a person sees the output.
        /// When Python reads the output, stdout is a pipe already and nothing changes.
        public static void Init()
        {
            IntPtr h = Native.GetStdHandle(-11);
            if (h == IntPtr.Zero || h == new IntPtr(-1)) Native.AttachConsole(-1);
        }
        public static void Raw(byte[] b)
        {
            if (stdout == null) stdout = Console.OpenStandardOutput();
            stdout.Write(b, 0, b.Length);
            stdout.Flush();
        }
        /// JSON with ASCII characters only (\uXXXX for the others), so each decoder reads it.
        public static string Json(object o)
        {
            string json = new JavaScriptSerializer().Serialize(o);
            StringBuilder sb = new StringBuilder(json.Length + 16);
            foreach (char c in json)
            {
                if (c > 126) sb.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                else sb.Append(c);
            }
            return sb.ToString();
        }
        public static void Emit(object o) { Raw(Encoding.ASCII.GetBytes(Json(o) + "\n")); }
        public static void Err(string msg)
        {
            try
            {
                byte[] b = Encoding.UTF8.GetBytes(msg + "\n");
                Stream s = Console.OpenStandardError();
                s.Write(b, 0, b.Length); s.Flush();
            }
            catch (Exception) { }
        }
        public static SortedDictionary<string, object> Dict(params object[] kv)
        {
            SortedDictionary<string, object> d = new SortedDictionary<string, object>(StringComparer.Ordinal);
            for (int i = 0; i + 1 < kv.Length; i += 2) d[(string)kv[i]] = kv[i + 1];
            return d;
        }
    }

    // ------------------------------------------------------------ UI Automation

    class Field
    {
        public AutomationElement E;
        public SortedDictionary<string, object> D;
        public System.Windows.Rect Raw;
    }

    static class Ax
    {
        static readonly string[] webClasses = { "Chrome_WidgetWin_1", "Chrome_WidgetWin_0", "MozillaWindowClass" };
        static readonly Condition fieldTypes = new OrCondition(
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Edit),
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document),
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.ComboBox));

        public static string Home()
        {
            string h = Environment.GetEnvironmentVariable("KEYCONDOM_HOME");
            if (string.IsNullOrEmpty(h)) h = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".keycondom");
            return h;
        }
        static string ClassOf(IntPtr h)
        {
            StringBuilder sb = new StringBuilder(256);
            Native.GetClassName(h, sb, sb.Capacity);
            return sb.ToString();
        }
        /// A browser or an Electron app: it builds its page tree only when a client asks for it.
        static bool IsWebWindow(IntPtr h) { return Array.IndexOf(webClasses, ClassOf(h)) >= 0; }

        static System.Windows.Rect WindowRect(IntPtr h)
        {
            RECT r;
            if (h == IntPtr.Zero || !Native.GetWindowRect(h, out r)) return System.Windows.Rect.Empty;
            return new System.Windows.Rect(r.Left, r.Top, r.Right - r.Left, r.Bottom - r.Top);
        }

        static string ValueOf(AutomationElement e)
        {
            object vp;
            try { if (e.TryGetCurrentPattern(ValuePattern.Pattern, out vp)) return ((ValuePattern)vp).Current.Value; }
            catch (Exception) { }
            return null;
        }

        public static bool IsEditable(AutomationElement e)
        {
            try
            {
                AutomationElement.AutomationElementInformation c = e.Current;
                ControlType ct = c.ControlType;
                if (ct != ControlType.Edit && ct != ControlType.Document && ct != ControlType.ComboBox) return false;
                if (!c.IsEnabled) return false;
                object vp;
                if (e.TryGetCurrentPattern(ValuePattern.Pattern, out vp))
                {
                    try { return !((ValuePattern)vp).Current.IsReadOnly; } catch (Exception) { return true; }
                }
                return ct == ControlType.Edit;
            }
            catch (Exception) { return false; }
        }

        static string Role(AutomationElement e)
        {
            AutomationElement.AutomationElementInformation c = e.Current;
            ControlType ct = c.ControlType;
            if (ct == ControlType.Edit)
            {
                int h = c.NativeWindowHandle;
                if (h != 0 && (Native.GetWindowLong(new IntPtr(h), -16) & 0x4) != 0) return "AXTextArea";   // ES_MULTILINE
                return "AXTextField";
            }
            if (ct == ControlType.Document) return "AXTextArea";
            if (ct == ControlType.ComboBox) return "AXComboBox";
            string n = ct.ProgrammaticName;
            int dot = n.LastIndexOf('.');
            return "AX" + (dot >= 0 ? n.Substring(dot + 1) : n);
        }

        static void AddPart(List<string> parts, string s)
        {
            if (s == null) return;
            s = s.Trim();
            if (s.Length > 0 && !parts.Contains(s)) parts.Add(s);
        }
        /// Name / LabeledBy / HelpText; the AutomationId if there is no other. Never the value.
        static string Label(AutomationElement e)
        {
            List<string> parts = new List<string>();
            AutomationElement.AutomationElementInformation c = e.Current;
            AddPart(parts, c.Name);
            try { AutomationElement lb = c.LabeledBy; if (lb != null) AddPart(parts, lb.Current.Name); } catch (Exception) { }
            AddPart(parts, c.HelpText);
            if (parts.Count == 0) AddPart(parts, c.AutomationId);
            // some apps give the text of the field as its name: such a part is left out
            string v = ValueOf(e);
            if (!string.IsNullOrEmpty(v)) parts.RemoveAll(s => s == v || (v.Length >= 6 && s.Contains(v)));
            return string.Join(" / ", parts.ToArray());
        }

        /// The part of a frame that is on a screen and in its window. A window can hang off the screen.
        static System.Windows.Rect Visible(System.Windows.Rect f, System.Windows.Rect win)
        {
            System.Windows.Rect r = f;
            if (!win.IsEmpty) r.Intersect(win);
            if (!r.IsEmpty) r.Intersect(Native.Desktop());
            return r.IsEmpty || r.Width < 8 || r.Height < 4 ? f : r;
        }

        static Field Describe(AutomationElement e, System.Windows.Rect win)
        {
            System.Windows.Rect raw;
            try { raw = e.Current.BoundingRectangle; } catch (Exception) { return null; }
            if (raw.IsEmpty || double.IsInfinity(raw.Width) || double.IsNaN(raw.Width) || raw.Width <= 1 || raw.Height <= 1) return null;
            System.Windows.Rect f = Visible(raw, win);
            bool secure = false;
            try { secure = e.Current.IsPassword; } catch (Exception) { }
            Field fd = new Field();
            fd.E = e; fd.Raw = raw;
            bool doc = false;
            try { doc = e.Current.ControlType == ControlType.Document; } catch (Exception) { }
            fd.D = Out.Dict("x", f.X, "y", f.Y, "w", f.Width, "h", f.Height, "role", Role(e),
                            "subrole", secure ? "AXSecureTextField" : "", "label", Label(e), "editable", IsEditable(e),
                            "document", doc);
            return fd;
        }

        static AutomationElement GetFocused()
        {
            try { return AutomationElement.FocusedElement; } catch (Exception) { return null; }
        }
        /// The focused element, only if it belongs to the app of `front` (its process or a child of it, such as a
        /// WebView2 or browser helper). UI Automation can report the focus of another window, for example the
        /// agent's own app that took the foreground back: that element is never the target.
        static AutomationElement OwnFocus(IntPtr front)
        {
            AutomationElement e = GetFocused();
            if (e == null) return null;
            uint pid;
            Native.GetWindowThreadProcessId(front, out pid);
            int ep;
            try { ep = e.Current.ProcessId; } catch (Exception) { return null; }
            if ((uint)ep == pid || Procs.Chain((uint)ep).Contains(pid)) return e;
            return null;
        }
        static AutomationElement Focused(IntPtr front)
        {
            AutomationElement e = OwnFocus(front);
            if ((e == null || !IsEditable(e)) && IsWebWindow(front))
            {
                Thread.Sleep(400);
                AutomationElement again = OwnFocus(front);
                if (again != null) e = again;
            }
            return e;
        }

        static List<Field> Walk(AutomationElement win, System.Windows.Rect wr, out int webAreas, out int webLive)
        {
            webAreas = 0; webLive = 0;
            List<Field> list = new List<Field>();
            AutomationElementCollection all;
            try { all = win.FindAll(TreeScope.Subtree, fieldTypes); } catch (Exception) { return list; }
            foreach (AutomationElement e in all)
            {
                try
                {
                    AutomationElement.AutomationElementInformation c = e.Current;
                    if (c.ControlType == ControlType.Document && (c.FrameworkId == "Chrome" || c.FrameworkId == "Gecko"))
                    {
                        webAreas++;
                        if (TreeWalker.ControlViewWalker.GetFirstChild(e) != null) webLive++;
                    }
                    if (!c.IsKeyboardFocusable || !IsEditable(e)) continue;
                    if (c.ControlType == ControlType.Edit)
                    {
                        // the text part of an editable combo box: the combo box is the field
                        AutomationElement parent = TreeWalker.ControlViewWalker.GetParent(e);
                        if (parent != null && parent.Current.ControlType == ControlType.ComboBox && IsEditable(parent)) continue;
                    }
                    Field f = Describe(e, wr);
                    if (f != null) list.Add(f);
                }
                catch (Exception) { }
            }
            return list;
        }

        static List<Field> FindFields(IntPtr front)
        {
            List<Field> found = new List<Field>();
            if (front == IntPtr.Zero) return found;
            AutomationElement win;
            try { win = AutomationElement.FromHandle(front); } catch (Exception) { return found; }
            System.Windows.Rect wr = WindowRect(front);
            int webAreas, webLive;
            found = Walk(win, wr, out webAreas, out webLive);
            if (IsWebWindow(front))
            {
                // A browser builds the page tree in the background after the first request.
                // The address bar is there before the page fields are.
                uint pid;
                Native.GetWindowThreadProcessId(front, out pid);
                string mark = Path.Combine(Home(), "woke-" + pid.ToString(CultureInfo.InvariantCulture));
                bool woke = File.Exists(mark);
                if (webLive == 0 && (!woke || webAreas > 0 || found.Count == 0))
                {
                    Thread.Sleep(400);
                    found = Walk(win, wr, out webAreas, out webLive);
                    int tries = 0;
                    // first time for this app: wait for a page tree for 4 s at most; later only if an empty page is in view
                    while (webLive == 0 && (webAreas > 0 || !woke) && tries < 11)
                    {
                        Thread.Sleep(350); found = Walk(win, wr, out webAreas, out webLive); tries++;
                    }
                    if (Environment.GetEnvironmentVariable("KEYCONDOM_DEBUG") != null)
                        Out.Err("claw: web areas " + webAreas + ", with content " + webLive + ", tries " + tries + ", fields " + found.Count);
                    if (webLive > 0) { Thread.Sleep(300); found = Walk(win, wr, out webAreas, out webLive); }   // the tree can still grow for a moment
                    try { Directory.CreateDirectory(Home()); File.WriteAllBytes(mark, new byte[0]); } catch (Exception) { }
                }
            }
            found.Sort((a, b) =>
            {
                double ay = (double)a.D["y"], by = (double)b.D["y"];
                if (Math.Abs(ay - by) > 4) return ay.CompareTo(by);
                return ((double)a.D["x"]).CompareTo((double)b.D["x"]);
            });
            return found;
        }

        static Field Pick(List<Field> fields, string sel)
        {
            int i;
            if (int.TryParse(sel, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out i))
                return i >= 1 && i <= fields.Count ? fields[i - 1] : null;
            string want = sel.ToLowerInvariant();
            foreach (Field f in fields) if (((string)f.D["label"]).ToLowerInvariant() == want) return f;
            foreach (Field f in fields) if (((string)f.D["label"]).ToLowerInvariant().Contains(want)) return f;
            return null;
        }

        static string AppName(int pid, out string exe)
        {
            exe = "";
            try
            {
                Process p = Process.GetProcessById(pid);
                string name = p.ProcessName;
                exe = name + ".exe";
                try
                {
                    string d = p.MainModule.FileVersionInfo.FileDescription;
                    if (!string.IsNullOrEmpty(d) && d.Trim().Length > 0) name = d.Trim();
                }
                catch (Exception) { }
                return name;
            }
            catch (Exception) { return ""; }
        }

        public static int CmdRect()
        {
            SortedDictionary<string, object> o = Out.Dict("trusted", true);
            POINT m;
            Native.GetCursorPos(out m);
            o["mouse"] = Out.Dict("x", m.X, "y", m.Y);
            o["focus"] = null;
            IntPtr fg = Native.GetForegroundWindow();
            if (fg != IntPtr.Zero)
            {
                uint pid;
                Native.GetWindowThreadProcessId(fg, out pid);
                string exe;
                string name = AppName((int)pid, out exe);
                o["front"] = Out.Dict("pid", (int)pid, "bundle", exe, "name", name);
                AutomationElement f = Focused(fg);
                if (f != null)
                {
                    Field d = Describe(f, WindowRect(fg));
                    if (d != null) o["focus"] = d.D;
                }
            }
            Out.Emit(o);
            return 0;
        }

        /// Some apps (Electron) can block a UI Automation search for minutes. The search runs on its own
        /// thread; past the limit the answer is "no fields" with timeout = true, and the thread is left behind.
        const int FieldsLimitMs = 6000;
        static List<Field> FindFieldsWithin(IntPtr front, out bool timedOut)
        {
            List<Field> found = null;
            Thread t = new Thread(() => { try { found = FindFields(front); } catch (Exception) { found = new List<Field>(); } });
            t.IsBackground = true;
            t.SetApartmentState(ApartmentState.MTA);
            t.Start();
            timedOut = !t.Join(FieldsLimitMs);
            return timedOut || found == null ? new List<Field>() : found;
        }

        public static int CmdFields()
        {
            IntPtr fg = Native.GetForegroundWindow();
            bool timedOut;
            List<object> list = new List<object>();
            foreach (Field f in FindFieldsWithin(fg, out timedOut)) list.Add(f.D);
            Out.Emit(Out.Dict("trusted", true, "fields", list, "timeout", timedOut, "web", fg != IntPtr.Zero && IsWebWindow(fg)));
            return 0;
        }

        static string TitleOf(IntPtr h)
        {
            StringBuilder sb = new StringBuilder(512);
            Native.GetWindowText(h, sb, sb.Capacity);
            return sb.ToString();
        }
        static bool Cloaked(IntPtr h)
        {
            int v;
            try { return Native.DwmGetWindowAttribute(h, 14, out v, 4) == 0 && v != 0; } catch (Exception) { return false; }   // DWMWA_CLOAKED
        }

        /// claw raise <app> [pid,pid,...]: bring the top window of an app to the front. <app> is a process name
        /// ("iris" or "iris.exe"), or a part of the app name or of the window title. The pids (the agent and its
        /// parents) are never picked: their window is the one in front while the agent runs a command.
        public static int CmdRaise(string query, string skipArg)
        {
            HashSet<uint> skip = new HashSet<uint>();
            skip.Add((uint)Process.GetCurrentProcess().Id);
            if (!string.IsNullOrEmpty(skipArg))
                foreach (string s in skipArg.Split(','))
                {
                    uint v;
                    if (uint.TryParse(s.Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out v)) skip.Add(v);
                }
            string want = query.Trim().ToLowerInvariant();
            if (want.EndsWith(".exe")) want = want.Substring(0, want.Length - 4);
            if (want.Length == 0) { Out.Emit(Out.Dict("ok", false, "error", "no app name")); return 0; }
            Dictionary<uint, string[]> names = new Dictionary<uint, string[]>();
            // the best match wins: process name, then app name, then window title; in each, the top window
            IntPtr[] best = new IntPtr[3];
            uint[] bestPid = new uint[3];
            string[] bestTitle = new string[3];
            Native.EnumWindows((h, l) =>      // top of the z-order first
            {
                if (!Native.IsWindowVisible(h) || Cloaked(h)) return true;
                int ex = Native.GetWindowLong(h, -20);
                if ((ex & 0x80) != 0 || (ex & 0x20) != 0 || (ex & 0x08000000) != 0) return true;   // tool, click-through, no-activate (overlays)
                RECT r;
                if (!Native.GetWindowRect(h, out r) || r.Right - r.Left < 40 || r.Bottom - r.Top < 20) return true;
                uint pid;
                Native.GetWindowThreadProcessId(h, out pid);
                if (skip.Contains(pid)) return true;
                string[] n;
                if (!names.TryGetValue(pid, out n))
                {
                    string exe;
                    string app = AppName((int)pid, out exe);
                    n = new string[] { exe.ToLowerInvariant().Replace(".exe", ""), app.ToLowerInvariant() };
                    names[pid] = n;
                }
                string title = TitleOf(h);
                int rank = n[0] == want ? 0 : n[1].Contains(want) ? 1 : title.ToLowerInvariant().Contains(want) ? 2 : -1;
                if (rank >= 0 && best[rank] == IntPtr.Zero) { best[rank] = h; bestPid[rank] = pid; bestTitle[rank] = title; }
                return best[0] == IntPtr.Zero;
            }, IntPtr.Zero);
            int k = best[0] != IntPtr.Zero ? 0 : best[1] != IntPtr.Zero ? 1 : 2;
            IntPtr hit = best[k];
            uint hitPid = bestPid[k];
            string hitTitle = bestTitle[k] ?? "";
            if (hit == IntPtr.Zero) { Out.Emit(Out.Dict("ok", false, "error", "no window")); return 0; }
            if (Native.IsIconic(hit)) Native.ShowWindow(hit, 9);    // SW_RESTORE
            Native.ForceFront(hit);
            for (int i = 0; i < 20 && Native.GetForegroundWindow() != hit; i++)
            {
                Thread.Sleep(50);
                if (i == 6) Native.ForceFront(hit);
            }
            bool front = Native.GetForegroundWindow() == hit;
            string exe2;
            Out.Emit(Out.Dict("ok", front, "pid", (int)hitPid, "name", AppName((int)hitPid, out exe2), "title", hitTitle,
                              "error", front ? "" : "the window did not come to the front"));
            return 0;
        }

        public static int CmdFocus(string sel)
        {
            bool timedOut;
            Field f = Pick(FindFieldsWithin(Native.GetForegroundWindow(), out timedOut), sel);
            if (f == null) { Out.Emit(Out.Dict("ok", false, "error", "no field matches")); return 0; }
            string method = "uia";
            try { f.E.SetFocus(); } catch (Exception) { }
            Thread.Sleep(150);
            System.Windows.Rect now = System.Windows.Rect.Empty;
            AutomationElement fe = GetFocused();
            try { if (fe != null) now = fe.Current.BoundingRectangle; } catch (Exception) { }
            if (now.IsEmpty || !now.IntersectsWith(f.Raw) || now.Width > f.Raw.Width * 1.5 + 8)
            {
                method = "click";
                double cx = (double)f.D["x"] + (double)f.D["w"] / 2, cy = (double)f.D["y"] + (double)f.D["h"] / 2;
                POINT back;
                Native.GetCursorPos(out back);
                Native.SetCursorPos((int)Math.Round(cx), (int)Math.Round(cy));
                Thread.Sleep(30);
                Native.SendMouse(0x0002); Thread.Sleep(40); Native.SendMouse(0x0004);
                Thread.Sleep(120);
                Native.SetCursorPos(back.X, back.Y);
            }
            SortedDictionary<string, object> o = new SortedDictionary<string, object>(f.D, StringComparer.Ordinal);
            o["ok"] = true; o["method"] = method;
            Out.Emit(o);
            return 0;
        }

        /// The only place a secret passes: raw UTF-8 on stdout, nothing else. It is never logged.
        public static int CmdValue(string sel)
        {
            IntPtr fg = Native.GetForegroundWindow();
            if (fg == IntPtr.Zero) return 2;
            AutomationElement e;
            if (sel == "focused") e = Focused(fg);
            else { bool timedOut; Field f = Pick(FindFieldsWithin(fg, out timedOut), sel); e = f == null ? null : f.E; }
            if (e == null) return 3;
            string v = ValueOf(e);
            if (string.IsNullOrEmpty(v))
            {
                object tp;
                try
                {
                    if (e.TryGetCurrentPattern(TextPattern.Pattern, out tp))
                    {
                        string text = ((TextPattern)tp).DocumentRange.GetText(-1);
                        if (!string.IsNullOrEmpty(text)) v = text;
                    }
                }
                catch (Exception) { }
            }
            if (v == null) return 3;
            Out.Raw(new UTF8Encoding(false).GetBytes(v));
            return 0;
        }

        public static int PasteKey()
        {
            const ushort ctrl = 0x11, vkV = 0x56;
            Native.SendKey(ctrl, false); Thread.Sleep(20);
            Native.SendKey(vkV, false); Thread.Sleep(20);
            Native.SendKey(vkV, true); Thread.Sleep(20);
            Native.SendKey(ctrl, true); Thread.Sleep(20);
            return 0;
        }
    }

    // ------------------------------------------------------------ clipboard and processes

    static class Clip
    {
        static T Retry<T>(Func<T> f)
        {
            for (int i = 0; ; i++)
            {
                try { return f(); }
                catch (ExternalException) { if (i >= 20) throw; Thread.Sleep(50); }
            }
        }
        public static int Get()
        {
            string s = Retry(() => Clipboard.ContainsText(TextDataFormat.UnicodeText) ? Clipboard.GetText(TextDataFormat.UnicodeText) : "");
            Out.Raw(new UTF8Encoding(false).GetBytes(s ?? ""));
            return 0;
        }
        public static int Set()
        {
            MemoryStream ms = new MemoryStream();
            Console.OpenStandardInput().CopyTo(ms);
            string text = new UTF8Encoding(false).GetString(ms.ToArray());
            if (text.Length > 0 && text[0] == '﻿') text = text.Substring(1);
            if (text.Length == 0) return Clear();
            DataObject d = new DataObject();
            d.SetData(DataFormats.UnicodeText, text);
            // a key stays out of the clipboard history (Win+V) and out of the cloud clipboard
            d.SetData("ExcludeClipboardContentFromMonitorProcessing", new MemoryStream(new byte[] { 0, 0, 0, 0 }));
            d.SetData("CanIncludeInClipboardHistory", new MemoryStream(BitConverter.GetBytes(0)));
            d.SetData("CanUploadToCloudClipboard", new MemoryStream(BitConverter.GetBytes(0)));
            Clipboard.SetDataObject(d, true, 20, 50);
            return 0;
        }
        public static int Clear()
        {
            Retry(() => { Clipboard.Clear(); return 0; });
            return 0;
        }
    }

    static class Procs
    {
        public static long Created(uint pid)
        {
            IntPtr h = Native.OpenProcess(0x1000, false, pid);
            if (h == IntPtr.Zero) return 0;
            long c, e, k, u;
            bool ok = Native.GetProcessTimes(h, out c, out e, out k, out u);
            Native.CloseHandle(h);
            return ok ? c : 0;
        }
        public static string CommandLine(uint pid)
        {
            IntPtr h = Native.OpenProcess(0x1000, false, pid);
            if (h == IntPtr.Zero) return null;
            IntPtr buf = IntPtr.Zero;
            try
            {
                uint size = 8192, need;
                buf = Marshal.AllocHGlobal((int)size);
                int st = Native.NtQueryInformationProcess(h, 60, buf, size, out need);
                if (st != 0 && need > size && need <= 1048576)
                {
                    Marshal.FreeHGlobal(buf);
                    buf = Marshal.AllocHGlobal((int)need);
                    st = Native.NtQueryInformationProcess(h, 60, buf, need, out need);
                }
                if (st != 0) return null;
                UNICODE_STRING u = (UNICODE_STRING)Marshal.PtrToStructure(buf, typeof(UNICODE_STRING));
                if (u.Buffer == IntPtr.Zero || u.Length == 0) return "";
                return Marshal.PtrToStringUni(u.Buffer, u.Length / 2);
            }
            catch (Exception) { return null; }
            finally
            {
                if (buf != IntPtr.Zero) Marshal.FreeHGlobal(buf);
                Native.CloseHandle(h);
            }
        }
        /// The pid and its parents, up to the root. A parent pid that is younger than its child is a new
        /// process with an old number: the chain stops there.
        public static int Ancestors(string arg)
        {
            List<object> chain = new List<object>();
            foreach (uint p in Chain(uint.Parse(arg, CultureInfo.InvariantCulture))) chain.Add((long)p);
            Out.Emit(chain);
            return 0;
        }
        public static List<uint> Chain(uint pid)
        {
            Dictionary<uint, uint> parent = new Dictionary<uint, uint>();
            IntPtr snap = Native.CreateToolhelp32Snapshot(2, 0);
            if (snap != IntPtr.Zero && snap != new IntPtr(-1))
            {
                PROCESSENTRY32 e = new PROCESSENTRY32();
                e.dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32));
                if (Native.Process32FirstW(snap, ref e))
                {
                    do { parent[e.th32ProcessID] = e.th32ParentProcessID; } while (Native.Process32NextW(snap, ref e));
                }
                Native.CloseHandle(snap);
            }
            List<uint> chain = new List<uint>();
            HashSet<uint> seen = new HashSet<uint>();
            uint cur = pid;
            long curTime = Created(cur);
            while (cur != 0 && !seen.Contains(cur))
            {
                chain.Add(cur);
                seen.Add(cur);
                uint pp;
                if (!parent.TryGetValue(cur, out pp) || pp == 0) break;
                long pt = Created(pp);
                if (pt != 0 && curTime != 0 && pt > curTime) break;
                cur = pp; curTime = pt;
            }
            return chain;
        }
    }

    // ------------------------------------------------------------ the overlay

    /// A click-through, topmost, layered window with per-pixel alpha. It covers only the box of the
    /// animation and moves with it, so that each frame copies few pixels.
    class LayerWin : NativeWindow
    {
        IntPtr memDC, dib, oldBmp;
        int capW, capH;
        Bitmap bmp;
        Graphics gfx;

        public LayerWin(int x, int y)
        {
            CreateParams cp = new CreateParams();
            cp.Caption = "Key Condom";
            cp.X = x; cp.Y = y; cp.Width = 1; cp.Height = 1;
            cp.Style = unchecked((int)0x80000000);                                       // WS_POPUP
            cp.ExStyle = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000 | 0x00000008; // LAYERED TRANSPARENT TOOLWINDOW NOACTIVATE TOPMOST
            CreateHandle(cp);
            memDC = Native.CreateCompatibleDC(IntPtr.Zero);
            Native.ShowWindow(Handle, 4);                                                // SW_SHOWNOACTIVATE
        }

        public void Raise()
        {
            Native.SetWindowPos(Handle, new IntPtr(-1), 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010);   // TOPMOST, no move, no size, no activate
        }

        void Ensure(int w, int h)
        {
            if (w <= capW && h <= capH && dib != IntPtr.Zero) return;
            int nw = Math.Max(w, capW), nh = Math.Max(h, capH);
            nw = (nw + 63) / 64 * 64; nh = (nh + 63) / 64 * 64;
            if (gfx != null) { gfx.Dispose(); gfx = null; }
            if (bmp != null) { bmp.Dispose(); bmp = null; }
            if (dib != IntPtr.Zero) { Native.SelectObject(memDC, oldBmp); Native.DeleteObject(dib); dib = IntPtr.Zero; }
            BITMAPINFOHEADER bi = new BITMAPINFOHEADER();
            bi.biSize = 40; bi.biWidth = nw; bi.biHeight = -nh; bi.biPlanes = 1; bi.biBitCount = 32;
            IntPtr bits;
            dib = Native.CreateDIBSection(memDC, ref bi, 0, out bits, IntPtr.Zero, 0);
            if (dib == IntPtr.Zero) throw new OutOfMemoryException("CreateDIBSection " + nw + "x" + nh);
            oldBmp = Native.SelectObject(memDC, dib);
            bmp = new Bitmap(nw, nh, nw * 4, PixelFormat.Format32bppPArgb, bits);
            gfx = Graphics.FromImage(bmp);
            capW = nw; capH = nh;
        }

        public void Render(Sim sim, System.Windows.Rect desk)
        {
            R e = sim.Extent();
            int x0 = (int)Math.Floor(M.Clamp(e.MinX - 2, desk.Left, desk.Right));
            int y0 = (int)Math.Floor(M.Clamp(e.MinY - 2, desk.Top, desk.Bottom));
            int x1 = (int)Math.Ceiling(M.Clamp(e.MaxX + 2, desk.Left, desk.Right));
            int y1 = (int)Math.Ceiling(M.Clamp(e.MaxY + 2, desk.Top, desk.Bottom));
            int w = Math.Max(1, x1 - x0), h = Math.Max(1, y1 - y0);
            Ensure(w, h);
            gfx.ResetTransform();
            gfx.ResetClip();
            gfx.CompositingMode = CompositingMode.SourceCopy;
            using (SolidBrush clear = new SolidBrush(Color.Transparent)) gfx.FillRectangle(clear, 0, 0, w, h);
            gfx.CompositingMode = CompositingMode.SourceOver;
            gfx.SetClip(new Rectangle(0, 0, w, h));
            G g = new G(gfx, w, h);
            g.Translate(-x0, -y0);
            sim.Draw(g);
            gfx.Flush(FlushIntention.Sync);
            Native.GdiFlush();
            POINT dst = new POINT(x0, y0), src = new POINT(0, 0);
            SIZE size = new SIZE(); size.CX = w; size.CY = h;
            BLENDFUNCTION bf = new BLENDFUNCTION(); bf.BlendOp = 0; bf.SourceConstantAlpha = 255; bf.AlphaFormat = 1;
            Native.UpdateLayeredWindow(Handle, IntPtr.Zero, ref dst, ref size, memDC, ref src, 0, ref bf, 2);
        }
    }

    static class Overlay
    {
        static string pidFile, logFile;

        static bool Alive(int pid)
        {
            try
            {
                Process p = Process.GetProcessById(pid);
                return !p.HasExited && string.Equals(p.ProcessName, Process.GetCurrentProcess().ProcessName, StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception) { return false; }
        }
        static void Log(Exception ex)
        {
            try { File.AppendAllText(logFile, DateTime.Now.ToString("s", CultureInfo.InvariantCulture) + " " + ex + "\n"); } catch (Exception) { }
        }
        static void Quit()
        {
            try
            {
                if (File.ReadAllText(pidFile).Trim() == Process.GetCurrentProcess().Id.ToString(CultureInfo.InvariantCulture)) File.Delete(pidFile);
            }
            catch (Exception) { }
            Environment.Exit(0);
        }
        static string SafeName(string id)
        {
            StringBuilder sb = new StringBuilder();
            foreach (char c in id ?? "") if (char.IsLetterOrDigit(c) || c == '_' || c == '-' || c == '.') sb.Append(c);
            string s = sb.ToString().Trim('.');
            return s.Length == 0 ? "0" : s;
        }
        static string Str(Dictionary<string, object> c, string k) { object o; return c.TryGetValue(k, out o) ? o as string : null; }
        static double? Num(Dictionary<string, object> c, string k)
        {
            object o;
            if (!c.TryGetValue(k, out o) || o == null || o is string || o is bool) return null;
            try { return Convert.ToDouble(o, CultureInfo.InvariantCulture); } catch (Exception) { return null; }
        }

        static void Poll(Sim sim, string inDir)
        {
            string[] files;
            try { files = Directory.GetFiles(inDir, "*.json"); } catch (Exception) { return; }
            Array.Sort(files, StringComparer.Ordinal);
            JavaScriptSerializer js = new JavaScriptSerializer();
            foreach (string file in files)
            {
                Dictionary<string, object> c = null;
                try { c = js.DeserializeObject(File.ReadAllText(file, Encoding.UTF8)) as Dictionary<string, object>; } catch (Exception) { }
                try { File.Delete(file); } catch (Exception) { }
                if (c == null) continue;
                string op = Str(c, "op");
                string key = Str(c, "name") ?? "key";
                double? x = Num(c, "x"), y = Num(c, "y"), len = Num(c, "len");
                int count = len.HasValue ? (int)len.Value : 20;
                switch (op)
                {
                    case "grab":
                        R? at = null;
                        if (x.HasValue && y.HasValue) at = new R(x.Value, y.Value, Num(c, "w") ?? 28, Num(c, "h") ?? 28);
                        sim.demoText = key == "demo" ? Str(c, "demo") : null;
                        sim.Grab(key, at, count);
                        break;
                    case "put":
                        if (!x.HasValue || !y.HasValue) continue;
                        sim.held.Add(key);
                        sim.Put(SafeName(Str(c, "id") ?? "0"), new R(x.Value, y.Value, Num(c, "w") ?? 0, Num(c, "h") ?? 0), count);
                        break;
                    case "drop":
                        sim.Drop(key);
                        break;
                    case "quit":
                        Quit();
                        break;
                }
            }
        }

        public static int Run()
        {
            string spool = Path.Combine(Ax.Home(), "claw");
            string inDir = Path.Combine(spool, "in"), outDir = Path.Combine(spool, "out");
            Directory.CreateDirectory(inDir);
            Directory.CreateDirectory(outDir);
            pidFile = Path.Combine(spool, "pid");
            logFile = Path.Combine(spool, "daemon.log");
            int me = Process.GetCurrentProcess().Id;
            try
            {
                int old = int.Parse(File.ReadAllText(pidFile).Trim(), CultureInfo.InvariantCulture);
                if (old != me && Alive(old)) return 0;
            }
            catch (Exception) { }
            File.WriteAllText(pidFile, me.ToString(CultureInfo.InvariantCulture));

            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
            Application.ThreadException += (s, e) => { Log(e.Exception); Quit(); };

            Sim.D = Native.PrimaryDpi() / 96.0;
            Sim.Z = 1.5 * Sim.D;
            System.Windows.Rect desk = Native.Desktop();
            int primaryW = Native.GetSystemMetrics(0);
            Sim sim = new Sim(new P(primaryW - 110 * Sim.D, 130 * Sim.D));
            sim.seed = (ulong)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds | 1UL;
            sim.onContact = id =>
            {
                try { File.WriteAllBytes(Path.Combine(outDir, SafeName(id)), new byte[0]); } catch (Exception ex) { Log(ex); }
            };
            LayerWin win = new LayerWin((int)desk.Left, (int)desk.Top);
            Native.timeBeginPeriod(1);

            Stopwatch clock = Stopwatch.StartNew();
            double last = 0;
            int tick = 0;
            System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
            timer.Interval = 15;
            timer.Tick += delegate
            {
                try
                {
                    tick++;
                    if (tick % 3 == 0) Poll(sim, inDir);
                    if (tick % 120 == 0) win.Raise();
                    if (!sim.Busy && tick % 2 == 1) return;   // 30 Hz at rest
                    double now = clock.Elapsed.TotalSeconds;
                    double dt = Math.Min(now - last, 0.05);
                    last = now;
                    while (dt > 1e-6) { double h = Math.Min(dt, 1.0 / 120); sim.Advance(h); dt -= h; }
                    win.Render(sim, desk);
                    if ((sim.done && sim.steps.Count == 0) || now > 3 * 3600) Quit();
                }
                catch (Exception ex) { Log(ex); Quit(); }
            };
            timer.Start();
            Application.Run();
            return 0;
        }
    }

    // ------------------------------------------------------------ test sheets (no window)

    static class Frames
    {
        static void DrawField(G g, R r, bool dark)
        {
            using (GraphicsPath p = G.RoundRect(r.X, r.Y, r.W, r.H, 6))
            {
                g.Fill(p, dark ? g.C(52, 54, 62) : g.C(255, 255, 255));
                g.Stroke(p, dark ? g.C(80, 82, 92) : g.C(200, 200, 206), 1, false);
            }
        }

        public static int Run(string dir)
        {
            Directory.CreateDirectory(dir);
            const double tw = 400, th = 330, z = 2;
            R source = new R(24, 150, 260, 26), field = new R(60, 282, 200, 34);
            double[] times = { 0.9, 1.9, 2.25, 2.5, 2.68, 2.8, 2.92, 3.02, 3.1, 3.22, 3.5, 3.8, 4.3, 6.75, 6.95, 7.15, 7.45, 9.7, 10.05, 10.5 };
            Sim sim = new Sim(new P(330, 80));
            double contact = -1;
            sim.onContact = id => { contact = sim.t; };
            sim.Grab("demo", source, 20);
            string sheet = Path.Combine(dir, "sheet.png"), close = Path.Combine(dir, "close.png");
            using (Bitmap bmp = new Bitmap((int)(tw * 5 * z), (int)(th * 4 * z), PixelFormat.Format32bppPArgb))
            using (Graphics gr = Graphics.FromImage(bmp))
            {
                G g = new G(gr, bmp.Width, bmp.Height);
                g.Scale(z, z);
                int next = 0;
                bool putSent = false;
                while (next < times.Length)
                {
                    if (sim.t >= 5.6 && !putSent) { sim.Put("1", field, 20); sim.Drop("demo"); putSent = true; }
                    sim.Advance(1.0 / 120);
                    if (sim.t < times[next]) continue;
                    int col = next % 5, row = next / 5;
                    bool dark = (next / 5) % 2 == 1;
                    g.Save();
                    g.Translate(col * tw, row * th);
                    g.ClipRect(0, 0, tw, th);
                    g.FillRect(0, 0, tw, th, dark ? g.C(30, 31, 36) : g.C(244, 244, 246));
                    DrawField(g, field, dark);
                    DrawField(g, source, dark);
                    sim.Draw(g);
                    g.Restore();
                    next++;
                }
                bmp.Save(sheet, ImageFormat.Png);
            }

            // close view: full at rest, in a shake, in the flip
            using (Bitmap bmp = new Bitmap(1600, 640, PixelFormat.Format32bppPArgb))
            using (Graphics gr = Graphics.FromImage(bmp))
            {
                G c = new G(gr, bmp.Width, bmp.Height);
                Color[] bgs = { c.C(244, 244, 246), c.C(58, 110, 190), c.C(30, 31, 36), c.C(244, 244, 246) };
                for (int i = 0; i < 4; i++) c.FillRect(i * 400, 0, 400, 640, bgs[i]);
                c.Scale(3, 3);
                for (int i = 0; i < 4; i++)
                {
                    Sim s = new Sim(new P(66 + i * 133.3, 80));
                    s.alpha.x = 1; s.alpha.to = 1; s.seed = (ulong)(77 + i * 13);
                    s.ShowWrapped(20);
                    if (i == 1) { s.shakeRot = 0.28; s.bend.x = -11; s.bend2.x = 4; s.act = 1; s.flutter = 2; }
                    if (i == 3)
                    {
                        s.evert = 0.3; s.bend.x = 5; s.act = 0.8; s.load = Sim.Load.Pour; s.loadT = 0;
                        foreach (Glyph gl in s.glyphs) gl.delay = 9;
                        s.Advance(1.0 / 120); s.Advance(1.0 / 120);
                    }
                    s.Draw(c);
                }
                bmp.Save(close, ImageFormat.Png);
            }
            Out.Raw(Encoding.ASCII.GetBytes("contact at " + contact.ToString("0.###", CultureInfo.InvariantCulture) + " s; wrote " + sheet + " and " + close + "\n"));
            return 0;
        }
    }

    // ------------------------------------------------------------ web view (Microsoft Edge WebView2)

    // The WebView2 files (Microsoft.Web.WebView2.Core.dll, ...WinForms.dll, WebView2Loader.dll) sit next to claw.exe.
    // .NET loads an assembly when the first method that names one of its types is compiled. So each class that
    // names a WebView2 type (Probe, WebShut, AppForm, AppHost, SignForm, PopupForm, SignHost) is called only after
    // WebHost.Why() said that the files and the runtime are there. Every other verb works with no WebView2 files.

    static class WebHost
    {
        public const int NoRuntime = 69;
        const string LockName = "claw.lock";
        static readonly string[] files = { "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll" };

        public static string Dir() { return Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory); }

        static string Missing()
        {
            foreach (string f in files) if (!File.Exists(Path.Combine(Dir(), f))) return f;
            return null;
        }

        /// null when a web view window can open here, else one line that says why not. It answers within 1.5 seconds.
        public static string Why()
        {
            string m = Missing();
            if (m != null) return "the file " + m + " is not next to claw.exe";
            string version = null, failed = null;
            Thread t = new Thread(delegate ()
            {
                try { version = Probe.Version(); }
                catch (Exception ex) { failed = ex.GetType().Name; }
            });
            t.IsBackground = true;
            t.Start();
            if (!t.Join(1500)) return "the Microsoft Edge WebView2 Runtime did not answer";
            if (failed != null) return "the Microsoft Edge WebView2 Runtime is not on this computer (" + failed + ")";
            if (string.IsNullOrEmpty(version)) return "the Microsoft Edge WebView2 Runtime is not on this computer";
            return null;
        }

        /// claw webview: {"webview": true} and 0, or {"webview": false} and 1. No window.
        public static int Cmd()
        {
            bool ok = Why() == null;
            Out.Emit(Out.Dict("webview", ok));
            return ok ? 0 : 1;
        }

        static FileStream lockFile;

        static bool DeleteTree(string path)
        {
            bool ok = true;
            try
            {
                foreach (string sub in Directory.GetDirectories(path))
                    if (!DeleteTree(sub)) ok = false;
                foreach (string f in Directory.GetFiles(path))
                {
                    try { File.Delete(f); }
                    catch (Exception)
                    {
                        try { File.SetAttributes(f, FileAttributes.Normal); File.Delete(f); }
                        catch (Exception) { ok = false; }
                    }
                }
                if (ok) Directory.Delete(path, false);
            }
            catch (Exception) { ok = false; }
            return ok;
        }

        /// Delete EBWebView and everything else inside `dir`, keeping claw.lock untouched until all contents are gone.
        static bool ClearContents(string dir)
        {
            if (!Directory.Exists(dir)) return true;
            bool ok = true;
            try
            {
                foreach (string sub in Directory.GetDirectories(dir))
                    if (!DeleteTree(sub)) ok = false;
                foreach (string f in Directory.GetFiles(dir))
                {
                    if (string.Equals(Path.GetFileName(f), LockName, StringComparison.OrdinalIgnoreCase)) continue;
                    try { File.Delete(f); }
                    catch (Exception)
                    {
                        try { File.SetAttributes(f, FileAttributes.Normal); File.Delete(f); }
                        catch (Exception) { ok = false; }
                    }
                }
            }
            catch (Exception) { ok = false; }
            return ok;
        }

        static bool RemoveLockAndDir(string dir)
        {
            try
            {
                string lk = Path.Combine(dir, LockName);
                if (File.Exists(lk))
                {
                    try { File.Delete(lk); }
                    catch (Exception) { File.SetAttributes(lk, FileAttributes.Normal); File.Delete(lk); }
                }
                if (Directory.Exists(dir)) Directory.Delete(dir, false);
                return !Directory.Exists(dir);
            }
            catch (Exception) { return !Directory.Exists(dir); }
        }

        static void LeaveUnlockedLock(string dir)
        {
            try
            {
                if (!Directory.Exists(dir)) return;
                string lk = Path.Combine(dir, LockName);
                if (!File.Exists(lk)) File.WriteAllBytes(lk, new byte[0]);
            }
            catch (Exception) { }
        }

        static void Sweep(string root, string skipDir)
        {
            try
            {
                string skipFull = null;
                try { if (skipDir != null) skipFull = Path.GetFullPath(skipDir); } catch (Exception) { }
                foreach (string d in Directory.GetDirectories(root, "keycondom-webview-*"))
                {
                    try
                    {
                        if (skipFull != null && string.Equals(Path.GetFullPath(d), skipFull, StringComparison.OrdinalIgnoreCase)) continue;
                        string lk = Path.Combine(d, LockName);
                        bool hadLock = File.Exists(lk);
                        if (hadLock)
                        {
                            FileStream f = null;
                            try { f = new FileStream(lk, FileMode.Open, FileAccess.ReadWrite, FileShare.None); }
                            catch (Exception) { continue; }          // a live program holds it
                            try { f.Dispose(); } catch (Exception) { }
                        }
                        else if (DateTime.UtcNow - Directory.GetLastWriteTimeUtc(d) < TimeSpan.FromMinutes(10)) continue;   // too new to know
                        if (ClearContents(d))
                        {
                            if (!RemoveLockAndDir(d) && hadLock) LeaveUnlockedLock(d);
                        }
                    }
                    catch (Exception) { }
                }
            }
            catch (Exception) { }
        }

        /// A new user data folder in %TEMP%, made at once; this process keeps claw.lock in it open until the end, so another
        /// start can tell a live folder from one that an earlier run left behind. Stale folders are swept in the background.
        public static string NewDataDir()
        {
            string root = Path.GetTempPath();
            string dir = Path.Combine(root, "keycondom-webview-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(Path.Combine(dir, "EBWebView"));      // the folder of the web view profile exists from the first moment
            try { lockFile = new FileStream(Path.Combine(dir, LockName), FileMode.Create, FileAccess.ReadWrite, FileShare.None); }
            catch (Exception) { }
            try
            {
                Thread t = new Thread(delegate () { Sweep(root, dir); });
                t.IsBackground = true;
                t.Start();
                t.Join(750);
            }
            catch (Exception) { }
            return dir;
        }

        static void ReleaseLock()
        {
            try { if (lockFile != null) lockFile.Dispose(); } catch (Exception) { }
            lockFile = null;
        }

        /// Delete the contents first (with retries up to about 8 seconds), then remove claw.lock and the folder last,
        /// and watch briefly so a late browser child cannot recreate it. If any file stays locked past the retry window,
        /// leave claw.lock closed and unlocked so the next start sweeps it at once.
        public static void DeleteDir(string dir, Action reap, Stopwatch total, bool watchLong)
        {
            if (string.IsNullOrEmpty(dir)) { ReleaseLock(); return; }
            Stopwatch sw = Stopwatch.StartNew();
            bool cleared = false;
            while (true)
            {
                try { Application.DoEvents(); } catch (Exception) { }
                if (!Directory.Exists(dir) || ClearContents(dir)) { cleared = true; break; }
                if (reap != null) { try { reap(); } catch (Exception) { } }
                if (sw.ElapsedMilliseconds >= 8000 || (total != null && total.ElapsedMilliseconds >= 8500 && sw.ElapsedMilliseconds >= 1500)) break;
                Thread.Sleep(100);
            }
            ReleaseLock();
            if (!cleared)
            {
                LeaveUnlockedLock(dir);
                return;
            }
            bool removed = false;
            for (int i = 0; i < 20; i++)
            {
                try { Application.DoEvents(); } catch (Exception) { }
                if (ClearContents(dir) && RemoveLockAndDir(dir)) { removed = true; break; }
                if (reap != null) { try { reap(); } catch (Exception) { } }
                Thread.Sleep(50);
            }
            if (!removed)
            {
                LeaveUnlockedLock(dir);
                return;
            }
            int watchMs = watchLong ? 400 : 300;
            Stopwatch watch = Stopwatch.StartNew();
            while (watch.ElapsedMilliseconds < watchMs)
            {
                Thread.Sleep(50);
                try { Application.DoEvents(); } catch (Exception) { }
                if (reap != null) { try { reap(); } catch (Exception) { } }
                if (!Directory.Exists(dir)) continue;
                removed = false;
                for (int i = 0; i < 20; i++)
                {
                    try { Application.DoEvents(); } catch (Exception) { }
                    if (ClearContents(dir) && RemoveLockAndDir(dir)) { removed = true; break; }
                    if (reap != null) { try { reap(); } catch (Exception) { } }
                    if (total != null && total.ElapsedMilliseconds >= 9500) break;
                    Thread.Sleep(50);
                }
                if (!removed)
                {
                    LeaveUnlockedLock(dir);
                    return;
                }
                if (total != null && total.ElapsedMilliseconds >= 9200) break;
                watch = Stopwatch.StartNew();
                watchMs = 300;
            }
            if (Directory.Exists(dir))
            {
                if (!(ClearContents(dir) && RemoveLockAndDir(dir))) LeaveUnlockedLock(dir);
            }
        }

        /// The client area gets the size in logical pixels (scaled to the main screen) and the window sits in the middle of it.
        public static void Place(Form f, int w, int h)
        {
            IntPtr unused = f.Handle;                       // with a window, the border sizes are known
            double s = Native.PrimaryDpi() / 96.0;
            Size want = new Size((int)Math.Round(w * s), (int)Math.Round(h * s));
            f.StartPosition = FormStartPosition.Manual;
            f.ClientSize = want;
            Size got = f.ClientSize;
            if (got != want) f.Size = new Size(f.Width + want.Width - got.Width, f.Height + want.Height - got.Height);
            // the whole window is inside the work area (the screen without the taskbar): on a small screen it gets smaller
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            if (f.Width > wa.Width || f.Height > wa.Height) f.Size = new Size(Math.Min(f.Width, wa.Width), Math.Min(f.Height, wa.Height));
            f.Location = new Point(wa.Left + Math.Max(0, (wa.Width - f.Width) / 2), wa.Top + Math.Max(0, (wa.Height - f.Height) / 2));
        }

        /// Browser arguments of both windows: the ones that the environment variable asks for (the option replaces the
        /// variable, so it is copied here), and no GPU: the pages are plain, and a computer with no usable GPU still draws them.
        public static string BrowserArguments()
        {
            string a = Environment.GetEnvironmentVariable("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS");
            return ((a ?? "").Trim() + " --disable-gpu").Trim();
        }

        public static void Trace(string line)
        {
            if (!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("KEYCONDOM_WEBVIEW_TRACE"))) Out.Err("claw trace: " + line);
        }

        public static void Front(Form f)
        {
            try { f.TopMost = true; f.TopMost = false; f.Activate(); Native.ForceFront(f.Handle); } catch (Exception) { }
        }
    }

    static class Probe
    {
        [MethodImpl(MethodImplOptions.NoInlining)]
        public static string Version() { return CoreWebView2Environment.GetAvailableBrowserVersionString(null); }
    }

    /// Tracks the browser processes of one CoreWebView2Environment and waits for them to exit at close.
    class WebShut
    {
        struct EdgeProc
        {
            public int Pid, ParentPid;
            public long Created;
        }

        readonly string folderTag;
        readonly int mePid;
        readonly long meCreated;
        readonly HashSet<int> knownPids = new HashSet<int>();
        readonly Dictionary<int, long> knownCreated = new Dictionary<int, long>();
        CoreWebView2Environment env;
        Process proc;
        int pid;
        bool prepared;
        bool controllerStarted;
        volatile bool exited;

        public WebShut(string dataDir)
        {
            folderTag = string.IsNullOrEmpty(dataDir) ? null : Path.GetFileName(dataDir.TrimEnd('\\', '/'));
            try
            {
                mePid = Process.GetCurrentProcess().Id;
                meCreated = Procs.Created((uint)mePid);
            }
            catch (Exception) { }
        }

        void Remember(int id, long created)
        {
            if (id <= 0) return;
            if (created == 0) created = Procs.Created((uint)id);
            lock (knownPids)
            {
                knownPids.Add(id);
                if (created != 0 && !knownCreated.ContainsKey(id)) knownCreated[id] = created;
            }
        }

        public void MarkControllerStarting()
        {
            controllerStarted = true;
        }

        public void Attach(CoreWebView2Environment e)
        {
            if (e == null) return;
            env = e;
            try
            {
                e.BrowserProcessExited += delegate (object s, CoreWebView2BrowserProcessExitedEventArgs a)
                {
                    if (a.BrowserProcessId != 0)
                    {
                        int id = (int)a.BrowserProcessId;
                        pid = id;
                        Remember(id, 0);
                    }
                    exited = true;
                };
            }
            catch (Exception) { }
        }

        public void Note(WebView2 w)
        {
            if (w == null || w.IsDisposed) return;
            try
            {
                if (w.CoreWebView2 != null && w.CoreWebView2.BrowserProcessId != 0)
                {
                    int id = (int)w.CoreWebView2.BrowserProcessId;
                    pid = id;
                    Remember(id, 0);
                }
            }
            catch (Exception) { }
        }

        List<int> ScanProcesses()
        {
            List<EdgeProc> edges = new List<EdgeProc>();
            try
            {
                IntPtr snap = Native.CreateToolhelp32Snapshot(2, 0);
                if (snap != IntPtr.Zero && snap != new IntPtr(-1))
                {
                    try
                    {
                        PROCESSENTRY32 e = new PROCESSENTRY32();
                        e.dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32));
                        if (Native.Process32FirstW(snap, ref e))
                        {
                            do
                            {
                                if (string.Equals(e.szExeFile, "msedgewebview2.exe", StringComparison.OrdinalIgnoreCase))
                                {
                                    EdgeProc ep = new EdgeProc();
                                    ep.Pid = (int)e.th32ProcessID;
                                    ep.ParentPid = (int)e.th32ParentProcessID;
                                    ep.Created = Procs.Created(e.th32ProcessID);
                                    edges.Add(ep);
                                }
                            }
                            while (Native.Process32NextW(snap, ref e));
                        }
                    }
                    finally { Native.CloseHandle(snap); }
                }
            }
            catch (Exception) { }
            List<int> alive = new List<int>();
            if (edges.Count == 0) return alive;
            lock (knownPids)
            {
                for (int i = 0; i < edges.Count; i++)
                {
                    EdgeProc ep = edges[i];
                    if (ep.Pid <= 0) continue;
                    if (knownPids.Contains(ep.Pid))
                    {
                        long prev;
                        if (knownCreated.TryGetValue(ep.Pid, out prev) && prev != 0 && ep.Created != 0 && prev != ep.Created)
                        {
                            knownPids.Remove(ep.Pid);
                            knownCreated.Remove(ep.Pid);
                        }
                        else
                        {
                            if (ep.Created != 0 && !knownCreated.ContainsKey(ep.Pid)) knownCreated[ep.Pid] = ep.Created;
                            continue;
                        }
                    }
                    bool match = mePid != 0 && ep.ParentPid == mePid && (meCreated == 0 || ep.Created == 0 || ep.Created >= meCreated);
                    if (!match && !string.IsNullOrEmpty(folderTag))
                    {
                        string cmd = Procs.CommandLine((uint)ep.Pid);
                        if (cmd != null && cmd.IndexOf(folderTag, StringComparison.OrdinalIgnoreCase) >= 0) match = true;
                    }
                    if (match)
                    {
                        knownPids.Add(ep.Pid);
                        if (ep.Created != 0) knownCreated[ep.Pid] = ep.Created;
                    }
                }
                bool added = true;
                while (added)
                {
                    added = false;
                    for (int i = 0; i < edges.Count; i++)
                    {
                        EdgeProc ep = edges[i];
                        if (ep.Pid <= 0 || knownPids.Contains(ep.Pid) || !knownPids.Contains(ep.ParentPid)) continue;
                        long pc;
                        if (!knownCreated.TryGetValue(ep.ParentPid, out pc) || pc == 0 || ep.Created == 0 || ep.Created >= pc)
                        {
                            knownPids.Add(ep.Pid);
                            if (ep.Created != 0) knownCreated[ep.Pid] = ep.Created;
                            added = true;
                        }
                    }
                }
                for (int i = 0; i < edges.Count; i++)
                    if (knownPids.Contains(edges[i].Pid)) alive.Add(edges[i].Pid);
            }
            return alive;
        }

        public void Scan()
        {
            ScanProcesses();
        }

        void KillPid(int id)
        {
            long want = 0;
            lock (knownPids) { knownCreated.TryGetValue(id, out want); }
            if (want != 0)
            {
                long now = Procs.Created((uint)id);
                if (now == 0 || now != want) return;
            }
            Process p = null;
            try
            {
                p = Process.GetProcessById(id);
                if (string.Equals(p.ProcessName, "msedgewebview2", StringComparison.OrdinalIgnoreCase)) p.Kill();
            }
            catch (Exception) { }
            finally { if (p != null) { try { p.Dispose(); } catch (Exception) { } } }
        }

        public void Reap(int waitMs)
        {
            List<int> alive = ScanProcesses();
            if (alive.Count == 0) return;
            foreach (int id in alive) KillPid(id);
            Stopwatch sw = Stopwatch.StartNew();
            while (sw.ElapsedMilliseconds < waitMs)
            {
                try { Application.DoEvents(); } catch (Exception) { }
                alive = ScanProcesses();
                if (alive.Count == 0) return;
                WaitGone(alive[0], 30);
            }
        }

        /// Open a handle to the browser process while the web view is still alive, before Form.Close disposes it.
        public void Prepare(WebView2 main, WebView2[] extraWebs)
        {
            if (pid == 0) Note(main);
            if (pid == 0 && extraWebs != null)
                foreach (WebView2 w in extraWebs) if (pid == 0) Note(w);
            if (pid != 0) Remember(pid, 0);
            if (prepared || pid == 0) return;
            prepared = true;
            if (exited) return;
            try { proc = Process.GetProcessById(pid); }
            catch (ArgumentException) { proc = null; exited = true; return; }
            catch (Exception) { proc = null; return; }
            try { if (proc.WaitForExit(0)) exited = true; }
            catch (Exception) { try { proc.Dispose(); } catch (Exception) { } proc = null; }
        }

        static bool WaitGone(int id, int ms)
        {
            Process p = null;
            try { p = Process.GetProcessById(id); }
            catch (ArgumentException) { return true; }
            catch (Exception) { if (ms > 0) Thread.Sleep(ms); return false; }
            try { return p.WaitForExit(ms); }
            catch (Exception) { if (ms > 0) Thread.Sleep(ms); return false; }
            finally { try { p.Dispose(); } catch (Exception) { } }
        }

        /// Hide the windows, dispose every WebView2 control and form, and wait for all browser processes of this folder to exit.
        public void Shutdown(Form host, WebView2 main, Form[] extraForms, WebView2[] extraWebs, Stopwatch total, bool failed)
        {
            if (extraForms != null)
                foreach (Form p in extraForms) { try { if (p != null && !p.IsDisposed) p.Hide(); } catch (Exception) { } }
            try { if (host != null && !host.IsDisposed) host.Hide(); } catch (Exception) { }
            try { Application.DoEvents(); } catch (Exception) { }
            Prepare(main, extraWebs);
            bool everSaw = pid != 0 || exited || ScanProcesses().Count > 0;
            if (extraWebs != null)
                foreach (WebView2 w in extraWebs) { try { if (w != null && !w.IsDisposed) w.Dispose(); } catch (Exception) { } }
            if (extraForms != null)
                foreach (Form p in extraForms)
                {
                    try { if (p != null && !p.IsDisposed) p.Close(); } catch (Exception) { }
                    try { if (p != null) p.Dispose(); } catch (Exception) { }
                }
            try
            {
                if (main != null && !main.IsDisposed)
                {
                    if (host != null && !host.IsDisposed) host.Controls.Remove(main);
                    main.Dispose();
                }
            }
            catch (Exception) { }
            try { if (host != null && !host.IsDisposed) host.Dispose(); } catch (Exception) { }
            try
            {
                int limit = failed ? 1000 : 3500;
                int unseenLimit = controllerStarted ? 600 : (env != null ? 150 : 100);
                Stopwatch sw = Stopwatch.StartNew();
                while (sw.ElapsedMilliseconds < limit && (total == null || total.ElapsedMilliseconds < 7500))
                {
                    try { Application.DoEvents(); } catch (Exception) { }
                    bool mainAlive = false;
                    if (proc != null)
                    {
                        try { mainAlive = !proc.WaitForExit(30); }
                        catch (Exception) { mainAlive = !exited; }
                    }
                    else if (pid != 0 && !exited)
                    {
                        mainAlive = !WaitGone(pid, 30);
                    }
                    List<int> alive = ScanProcesses();
                    if (mainAlive || pid != 0 || exited || alive.Count > 0) everSaw = true;
                    if (!mainAlive && alive.Count == 0)
                    {
                        if (everSaw)
                        {
                            Thread.Sleep(30);
                            try { Application.DoEvents(); } catch (Exception) { }
                            if (ScanProcesses().Count == 0) break;
                        }
                        else if (sw.ElapsedMilliseconds >= unseenLimit)
                        {
                            break;
                        }
                        else
                        {
                            Thread.Sleep(40);
                        }
                    }
                    else if (alive.Count > 0)
                    {
                        WaitGone(alive[0], 40);
                    }
                }
                Reap(500);
                try { Application.DoEvents(); } catch (Exception) { }
            }
            finally
            {
                if (proc != null) { try { proc.Dispose(); } catch (Exception) { } proc = null; }
                env = null;
            }
        }
    }

    // ------------------------------------------------------------ the program behind the page

    /// Runs `keycondom.exe <args>` from the folder of claw.exe, else `python keycondom.py <args>`. No console window.
    static class Child
    {
        static Process login;

        static string Quote(string s) { return "\"" + s + "\""; }

        public static ProcessStartInfo Command(string[] args)
        {
            string dir = WebHost.Dir();
            string exe = Path.Combine(dir, "keycondom.exe");
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.WorkingDirectory = dir;
            psi.UseShellExecute = false;
            if (File.Exists(exe))
            {
                psi.FileName = exe;
                psi.Arguments = string.Join(" ", args);
            }
            else
            {
                psi.FileName = "python";
                psi.Arguments = Quote(Path.Combine(dir, "keycondom.py")) + " " + string.Join(" ", args);
            }
            return psi;
        }

        /// The reply for the page: the JSON that the program printed, else {"ok":true} or {"error":...}.
        public static string Run(string[] args, bool isLogin)
        {
            ProcessStartInfo psi = Command(args);
            psi.CreateNoWindow = true;
            psi.RedirectStandardInput = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            Process p = null;
            try { p = Process.Start(psi); } catch (Exception) { p = null; }
            if (p == null) return Bridge.StartError;
            if (isLogin) login = p;
            StringBuilder err = new StringBuilder();
            Thread t = new Thread(delegate ()
            {
                try { string s = p.StandardError.ReadToEnd(); lock (err) err.Append(s); } catch (Exception) { }
            });
            t.IsBackground = true;
            t.Start();
            string text = "";
            try
            {
                p.StandardInput.Close();
                text = p.StandardOutput.ReadToEnd().Trim();
            }
            catch (Exception) { }
            p.WaitForExit();
            t.Join(2000);
            if (isLogin) login = null;
            if (text.StartsWith("{", StringComparison.Ordinal)) return text;
            if (p.ExitCode == 0) return "{\"ok\":true}";
            string msg;
            lock (err) msg = err.ToString().Trim().Replace("keycondom: ", "");
            return Out.Json(Out.Dict("error", msg));
        }

        /// The window closes while the sign-in runs: end it, and the sign-in window of keycondom with it.
        public static void KillLogin()
        {
            Process p = login;
            if (p == null) return;
            try
            {
                ProcessStartInfo k = new ProcessStartInfo("taskkill.exe", "/PID " + p.Id.ToString(CultureInfo.InvariantCulture) + " /T /F");
                k.UseShellExecute = false; k.CreateNoWindow = true;
                Process.Start(k);
            }
            catch (Exception) { }
        }

        /// keycondom onboard in a console of its own (the first run, when there is no web view).
        public static void StartOnboard()
        {
            ProcessStartInfo psi = Command(new string[] { "onboard" });
            psi.CreateNoWindow = false;
            Process.Start(psi);
        }
    }

    /// The ops of the page. The same table as the Mac window (claw.swift AppBridge).
    static class Bridge
    {
        public const string StartError = "{\"error\":\"Key Condom could not start its program. Install Key Condom again.\"}";
        const string Page = "https://publikhq.com/key-condom";

        static string[] Join(string[] a, IEnumerable<string> more)
        {
            List<string> l = new List<string>(a);
            l.AddRange(more);
            return l.ToArray();
        }

        // The short ops run one after the other in the order of the messages (refresh, status, update at the start of the
        // page must not start together). login and the demo ops take long and run on their own threads.
        static readonly BlockingCollection<Action> shortJobs = new BlockingCollection<Action>();
        static Thread worker;

        public static bool IsShort(string op)
        {
            return op == "status" || op == "refresh" || op == "update" || op == "integrate" || op == "open_page";
        }

        public static void Enqueue(Action job)
        {
            lock (shortJobs)
            {
                if (worker == null)
                {
                    worker = new Thread(delegate ()
                    {
                        foreach (Action a in shortJobs.GetConsumingEnumerable())
                        {
                            try { a(); } catch (Exception) { }
                        }
                    });
                    worker.IsBackground = true;
                    worker.Start();
                }
            }
            shortJobs.Add(job);
        }

        public static string Run(string op, List<string> flags, string[] place)
        {
            switch (op)
            {
                case "status": return Child.Run(new string[] { "status" }, false);
                case "login": return Child.Run(new string[] { "login" }, true);
                case "integrate": return Child.Run(Join(new string[] { "integrate", "--json" }, flags), false);
                case "demo": return Child.Run(new string[] { "demo" }, false);
                case "demo_grab": return Child.Run(Join(new string[] { "demo", "--phase", "grab" }, place), false);
                case "demo_put": return Child.Run(Join(new string[] { "demo", "--phase", "put" }, place), false);
                case "refresh": return Child.Run(new string[] { "refresh" }, false);
                case "update": return Child.Run(new string[] { "update", "--check" }, false);
                case "open_page":
                    try
                    {
                        ProcessStartInfo psi = new ProcessStartInfo(Page);
                        psi.UseShellExecute = true;
                        Process.Start(psi);
                        return "{\"ok\":true}";
                    }
                    catch (Exception) { return "{\"error\":\"Key Condom could not open the page.\"}"; }
                default: return "{}";
            }
        }

        public static Dictionary<string, object> Parse(string json)
        {
            try { return new JavaScriptSerializer().DeserializeObject(json) as Dictionary<string, object>; }
            catch (Exception) { return null; }
        }

        /// Only the two agent flags pass from `args`.
        public static List<string> Flags(Dictionary<string, object> m)
        {
            List<string> flags = new List<string>();
            object o;
            System.Collections.IEnumerable list = m.TryGetValue("args", out o) ? o as System.Collections.IEnumerable : null;
            if (list == null || o is string) return flags;
            foreach (object a in list)
            {
                string s = a as string;
                if (s == "--claude" || s == "--codex") flags.Add(s);
            }
            return flags;
        }

        /// [left, top, width, height] of the field in the page, or null.
        public static double[] Rect(Dictionary<string, object> m)
        {
            object o;
            System.Collections.IEnumerable list = m.TryGetValue("rect", out o) ? o as System.Collections.IEnumerable : null;
            if (list == null || o is string) return null;
            List<double> r = new List<double>();
            try { foreach (object v in list) r.Add(Convert.ToDouble(v, CultureInfo.InvariantCulture)); }
            catch (Exception) { return null; }
            return r.Count == 4 ? r.ToArray() : null;
        }
    }

    // ------------------------------------------------------------ the app window

    static class WebApp
    {
        /// claw app: 0 when the person closed the window, 69 when no window can open here.
        public static int Run()
        {
            string why = WebHost.Why();
            if (why != null) { Out.Err("claw app: " + why); return WebHost.NoRuntime; }
            string page = Path.Combine(WebHost.Dir(), "app.html");
            if (!File.Exists(page)) { Out.Err("claw app: app.html is not next to claw.exe"); return WebHost.NoRuntime; }
            return AppHost.Start(page);
        }

        /// claw open: the window, or the console first run when the window cannot open. For the Start menu and the installer.
        public static int Open()
        {
            int code = Run();
            if (code != WebHost.NoRuntime) return code;
            try { Child.StartOnboard(); return 0; }
            catch (Exception) { Out.Err("claw open: keycondom could not start"); return 1; }
        }
    }

    static class AppHost
    {
        public static int Start(string page)
        {
            // first: this mode cannot change once a control exists on the thread (the synchronization context makes one)
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
            SynchronizationContext.SetSynchronizationContext(new WindowsFormsSynchronizationContext());
            AppForm f = new AppForm(page);
            ThreadExceptionEventHandler onErr = delegate (object s, ThreadExceptionEventArgs e)
            {
                f.Fail("claw app: " + e.Exception.GetType().Name + ": " + e.Exception.Message, 1);
            };
            Application.ThreadException += onErr;
            try
            {
                f.Begin();
                if (!f.Exited) Application.Run();
                return f.Code;
            }
            finally
            {
                Application.ThreadException -= onErr;
                f.Cleanup();
            }
        }
    }

    class AppForm : Form
    {
        readonly string page, dataDir, shotPath;
        readonly WebShut shut;
        WebView2 web;
        Task startup;
        public bool Exited;
        public int Code;

        public AppForm(string page)
        {
            this.page = page;
            dataDir = WebHost.NewDataDir();
            shut = new WebShut(dataDir);
            shotPath = Environment.GetEnvironmentVariable("KEYCONDOM_APP_SHOT");
            Text = "Key Condom";
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            MinimizeBox = true;
            ShowInTaskbar = true;
            BackColor = Color.FromArgb(246, 245, 242);
        }

        string Url()
        {
            List<string> q = new List<string>();
            if (Environment.GetEnvironmentVariable("KEYCONDOM_AUTODEMO") != null) q.Add("autodemo=1");
            string extra = Environment.GetEnvironmentVariable("KEYCONDOM_APP_QUERY");
            if (!string.IsNullOrEmpty(extra)) q.Add(extra.TrimStart('?'));
            return new Uri(page).AbsoluteUri + (q.Count > 0 ? "?" + string.Join("&", q.ToArray()) : "");
        }

        string state = "starting";
        System.Windows.Forms.Timer watchdog;
        bool closing, earlyClose, failed, cleaned;
        CoreWebView2Environment env;

        bool HasPendingStartup()
        {
            return startup != null && !startup.IsCompleted;
        }

        void ExitLoop()
        {
            Exited = true;
            Application.ExitThread();
        }

        /// The web view failed or is stuck: say why in one line, hide the window at once, and leave the loop so Cleanup runs.
        public void Fail(string line, int code)
        {
            if (failed) return;
            failed = true;
            closing = true;
            Code = code;
            try { if (watchdog != null) watchdog.Stop(); } catch (Exception) { }
            Out.Err(line);
            try { Hide(); } catch (Exception) { }
            Child.KillLogin();
            ExitLoop();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (closing) { e.Cancel = true; return; }
            closing = true;
            if (state != "page loaded") earlyClose = true;
            try { if (watchdog != null) watchdog.Stop(); } catch (Exception) { }
            try { Hide(); } catch (Exception) { }
            if (HasPendingStartup())
            {
                earlyClose = true;
                e.Cancel = true;
                Child.KillLogin();
                ExitLoop();
                return;
            }
            shut.Prepare(web, null);
            base.OnFormClosing(e);
        }

        public void Begin()
        {
            startup = StartAsync();
        }

        /// The window shows at once, the web view starts after it. A web view that is not ready in 20 seconds ends the
        /// process with 70 and one line that says where it stopped. (Missing files and no runtime were refused before, with 69.)
        async Task StartAsync()
        {
            try
            {
                WebHost.Place(this, 600, 790);
                web = new WebView2();
                web.Dock = DockStyle.Fill;
                web.DefaultBackgroundColor = BackColor;
                Controls.Add(web);
                ActiveControl = web;                   // the keys go to the page
                Show();
                WebHost.Front(this);
                watchdog = new System.Windows.Forms.Timer();
                watchdog.Interval = 20000;
                watchdog.Tick += delegate { if (!closing) Fail("claw app: the web view is not ready after 20 seconds (" + state + ")", 70); };
                watchdog.Start();
                if (closing || IsDisposed) return;
                state = "creating the web view environment";
                CoreWebView2EnvironmentOptions options = new CoreWebView2EnvironmentOptions();
                options.AdditionalBrowserArguments = WebHost.BrowserArguments();
                env = await CoreWebView2Environment.CreateAsync(null, dataDir, options);
                shut.Attach(env);
                if (closing || IsDisposed) return;
                state = "creating the web view";
                shut.MarkControllerStarting();
                await web.EnsureCoreWebView2Async(env);
                shut.Note(web);
                if (closing || IsDisposed) return;
                state = "loading the page";
                CoreWebView2 core = web.CoreWebView2;
                core.Settings.AreDefaultContextMenusEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsZoomControlEnabled = false;
                core.Settings.AreBrowserAcceleratorKeysEnabled = false;
                core.NavigationStarting += OnNavigationStarting;
                core.FrameNavigationStarting += OnNavigationStarting;
                core.NewWindowRequested += OnNewWindow;
                core.WebMessageReceived += OnMessage;
                core.NavigationCompleted += OnNavigated;
                // whatever way a navigation starts (script, DevTools), no request for a web address leaves this window
                core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
                core.WebResourceRequested += delegate (object s, CoreWebView2WebResourceRequestedEventArgs e)
                {
                    Uri u;
                    if (Uri.TryCreate(e.Request.Uri, UriKind.Absolute, out u) && (u.Scheme == Uri.UriSchemeHttp || u.Scheme == Uri.UriSchemeHttps))
                    {
                        WebHost.Trace("request refused " + e.Request.Uri);
                        e.Response = env.CreateWebResourceResponse(null, 403, "Forbidden", "Content-Type: text/plain");
                    }
                };
                core.ProcessFailed += delegate (object s, CoreWebView2ProcessFailedEventArgs e)
                {
                    Out.Err("claw app: a web view process failed (" + e.ProcessFailedKind + ", " + e.Reason + ", exit code " + e.ExitCode + ")");
                };
                core.DocumentTitleChanged += delegate
                {
                    string t = core.DocumentTitle;
                    WebHost.Trace("document title: " + t);
                    Text = (t != null && t.StartsWith("bridge ", StringComparison.Ordinal)) ? t : "Key Condom";
                };
                string url = Url();
                WebHost.Trace("navigate to " + url);
                core.Navigate(url);
            }
            catch (Exception ex)
            {
                shut.Note(web);
                // the window was closed while the web view was starting (E_ABORT and the like): a normal close
                if (closing || IsDisposed) return;
                Fail("claw app: the web view did not start (" + ex.GetType().Name + ": " + ex.Message + ")", WebHost.NoRuntime);
            }
        }

        bool IsOurPage(string uri)
        {
            try
            {
                // the path only: the query (page=steps, bridge=status ...) and the fragment are not part of the file
                int cut = uri.IndexOfAny(new char[] { '?', '#' });
                Uri u = new Uri(cut >= 0 ? uri.Substring(0, cut) : uri);
                string mine = new Uri(page).LocalPath.Replace('/', '\\');
                return u.IsFile && string.Equals(u.LocalPath.Replace('/', '\\'), mine, StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception) { return false; }
        }

        // only the local page loads here: each other address is refused
        void OnNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            bool ours = IsOurPage(e.Uri);
            WebHost.Trace("navigation starting " + e.Uri + (ours ? "" : " (refused)"));
            if (!ours) e.Cancel = true;
        }

        void OnNewWindow(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
        }

        bool shotStarted;
        async void OnNavigated(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            WebHost.Trace("navigation completed: " + e.IsSuccess + " " + e.WebErrorStatus);
            if (!e.IsSuccess)
            {
                Out.Err("claw app: the page did not load (" + e.WebErrorStatus + ")");
                return;
            }
            state = "page loaded";
            if (watchdog != null) watchdog.Stop();
            try { web.Focus(); } catch (Exception) { }
            if (shotStarted || string.IsNullOrEmpty(shotPath)) return;
            shotStarted = true;
            try
            {
                await Task.Delay(3000);
                if (closing || IsDisposed) return;
                string full = Path.GetFullPath(shotPath);
                Directory.CreateDirectory(Path.GetDirectoryName(full));
                Code = (await SaveShot(full)) ? 0 : 1;
            }
            catch (Exception ex)
            {
                Out.Err("claw app: the picture was not saved (" + ex.GetType().Name + ": " + ex.Message + ")");
                Code = 1;
            }
            Close();
        }

        /// The picture of the client area: from the web view; when that does not answer in 10 seconds, copied from the screen.
        async Task<bool> SaveShot(string full)
        {
            try
            {
                using (MemoryStream ms = new MemoryStream())
                {
                    Task capture = web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, ms);
                    Task first = await Task.WhenAny(capture, Task.Delay(10000));
                    if (first == capture)
                    {
                        await capture;
                        File.WriteAllBytes(full, ms.ToArray());
                        return true;
                    }
                }
                Out.Err("claw app: the web view gave no picture in 10 seconds, copying the screen");
            }
            catch (Exception ex) { Out.Err("claw app: the web view gave no picture (" + ex.GetType().Name + ": " + ex.Message + "), copying the screen"); }
            try
            {
                Point o = web.PointToScreen(Point.Empty);
                using (Bitmap bmp = new Bitmap(web.Width, web.Height))
                {
                    using (Graphics g = Graphics.FromImage(bmp)) g.CopyFromScreen(o, Point.Empty, bmp.Size);
                    bmp.Save(full, ImageFormat.Png);
                }
                return true;
            }
            catch (Exception ex)
            {
                Out.Err("claw app: the screen could not be copied (" + ex.GetType().Name + ": " + ex.Message + ")");
                return false;
            }
        }

        // a message of the page: {id, op, args, rect}
        void OnMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            Dictionary<string, object> m;
            try
            {
                if (!IsOurPage(e.Source)) return;
                m = Bridge.Parse(e.WebMessageAsJson);
            }
            catch (Exception) { return; }
            object oid, oop;
            if (m == null || !m.TryGetValue("id", out oid) || !m.TryGetValue("op", out oop)) return;
            string op = oop as string;
            int id;
            try { id = Convert.ToInt32(oid, CultureInfo.InvariantCulture); } catch (Exception) { return; }
            if (op == null) return;
            if (op == "quit") { Close(); return; }
            List<string> flags = Bridge.Flags(m);
            // demo: the page gives the place of a fake field in its own view; the overlay needs it in screen pixels
            string[] place = new string[0];
            double[] r = Bridge.Rect(m);
            if (r != null)
            {
                Point o = web.PointToScreen(Point.Empty);
                double s = Native.DpiOf(Handle) / 96.0;
                place = new string[] { "--at", Px(o.X + r[0] * s) + "," + Px(o.Y + r[1] * s) + "," + Px(r[2] * s) + "," + Px(r[3] * s) };
            }
            Action job = delegate
            {
                string reply = Bridge.Run(op, flags, place);
                try { BeginInvoke(new MethodInvoker(delegate { Reply(id, reply); })); } catch (Exception) { }
            };
            if (Bridge.IsShort(op)) { Bridge.Enqueue(job); return; }
            Thread t = new Thread(delegate () { job(); });
            t.IsBackground = true;
            t.Start();
        }

        static string Px(double v) { return ((int)Math.Round(v)).ToString(CultureInfo.InvariantCulture); }

        void Reply(int id, string reply)
        {
            try
            {
                if (IsDisposed || web == null || web.CoreWebView2 == null) return;
                web.CoreWebView2.ExecuteScriptAsync("window.__reply(" + id.ToString(CultureInfo.InvariantCulture) + ", " + Out.Json(reply) + ")");
            }
            catch (Exception) { }
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            base.OnFormClosed(e);
            try { Hide(); } catch (Exception) { }
            Child.KillLogin();
            ExitLoop();
        }

        /// After the message loop: hide at once, finish any pending start, shut down the web view and its processes, then delete the folder.
        public void Cleanup()
        {
            if (cleaned) return;
            cleaned = true;
            Stopwatch total = Stopwatch.StartNew();
            try { if (watchdog != null) { watchdog.Stop(); watchdog.Dispose(); watchdog = null; } } catch (Exception) { }
            try { if (!IsDisposed) Hide(); } catch (Exception) { }
            Child.KillLogin();
            if (!failed && HasPendingStartup())
            {
                while (HasPendingStartup() && total.ElapsedMilliseconds < 4000)
                {
                    try { Application.DoEvents(); } catch (Exception) { }
                    shut.Scan();
                    if (!HasPendingStartup()) break;
                    Thread.Sleep(15);
                }
                try { Application.DoEvents(); } catch (Exception) { }
            }
            shut.Shutdown(this, web, null, null, total, failed);
            web = null;
            env = null;
            WebHost.DeleteDir(dataDir, delegate { shut.Reap(250); }, total, earlyClose || failed);
        }
    }

    // ------------------------------------------------------------ the sign-in window

    static class SignIn
    {
        /// claw signin <url>: prints done (exit 0) or closed (exit 1). 64: not a publik sign-in page. 69: no web view.
        public static int Run(string text)
        {
            string origin = Environment.GetEnvironmentVariable("PUBLIK_ORIGIN");
            if (string.IsNullOrEmpty(origin)) origin = "https://publikhq.com";
            // signin=popup: this window can open the small Google / GitHub window, so the page shows those buttons first
            string asked = text + (text.Contains("?") ? "&" : "?") + "signin=popup";
            Uri url, home;
            if (!text.StartsWith(origin + "/embed/", StringComparison.Ordinal) || !Uri.TryCreate(asked, UriKind.Absolute, out url)
                || !Uri.TryCreate(origin, UriKind.Absolute, out home)
                || !string.Equals(url.GetLeftPart(UriPartial.Authority), home.GetLeftPart(UriPartial.Authority), StringComparison.OrdinalIgnoreCase)
                || !url.AbsolutePath.StartsWith("/embed/", StringComparison.Ordinal))
            {
                Out.Err("claw signin: only a publik sign-in page is allowed");
                return 64;
            }
            string why = WebHost.Why();
            if (why != null) { Out.Err("claw signin: " + why); return WebHost.NoRuntime; }
            return SignHost.Start(asked);
        }
    }

    static class SignHost
    {
        public static int Start(string url)
        {
            // first: this mode cannot change once a control exists on the thread (the synchronization context makes one)
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
            SynchronizationContext.SetSynchronizationContext(new WindowsFormsSynchronizationContext());
            SignForm f = new SignForm(url);
            ThreadExceptionEventHandler onErr = delegate (object s, ThreadExceptionEventArgs e)
            {
                f.Fail("claw signin: " + e.Exception.GetType().Name + ": " + e.Exception.Message, 1);
            };
            Application.ThreadException += onErr;
            try
            {
                f.Begin();
                if (!f.Exited) Application.Run();
                return f.Code;
            }
            finally
            {
                Application.ThreadException -= onErr;
                f.Cleanup();
            }
        }
    }

    /// The small window of the Google and GitHub buttons. It shares the session of the sign-in window.
    class PopupForm : Form
    {
        public WebView2 web = new WebView2();
        public PopupForm()
        {
            Text = "Sign in with publik";
            FormBorderStyle = FormBorderStyle.Sizable;
            MinimizeBox = false;
            MaximizeBox = false;
            web.Dock = DockStyle.Fill;
        }
        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            base.OnFormClosed(e);
            try { Hide(); } catch (Exception) { }
            try { web.Dispose(); } catch (Exception) { }
        }
    }

    class SignForm : Form
    {
        readonly string url, dataDir;
        readonly WebShut shut;
        WebView2 web;
        CoreWebView2Environment env;
        Task startup;
        readonly List<PopupForm> popups = new List<PopupForm>();
        readonly List<Task> popupStarts = new List<Task>();
        bool done;
        System.Windows.Forms.Timer doneTimer;
        public bool Exited;
        public int Code = 1;

        public SignForm(string url)
        {
            this.url = url;
            dataDir = WebHost.NewDataDir();
            shut = new WebShut(dataDir);
            Text = "Sign in with publik";
            FormBorderStyle = FormBorderStyle.Sizable;
            MaximizeBox = true;
            MinimizeBox = true;
        }

        string state = "starting";
        System.Windows.Forms.Timer watchdog;
        bool closing, earlyClose, failed, finished, cleaned;

        static WebView2[] PopupWebs(PopupForm[] ps)
        {
            WebView2[] ws = new WebView2[ps.Length];
            for (int i = 0; i < ps.Length; i++) ws[i] = ps[i] != null ? ps[i].web : null;
            return ws;
        }

        void HidePopups()
        {
            foreach (PopupForm p in popups.ToArray())
            {
                try { if (p != null && !p.IsDisposed) p.Hide(); } catch (Exception) { }
            }
        }

        bool HasPendingStartup()
        {
            if (startup != null && !startup.IsCompleted) return true;
            for (int i = popupStarts.Count - 1; i >= 0; i--)
                if (!popupStarts[i].IsCompleted) return true;
            return false;
        }

        void ExitLoop()
        {
            Exited = true;
            Application.ExitThread();
        }

        void FinishClose()
        {
            if (finished) return;
            finished = true;
            if (!failed)
            {
                Out.Raw(Encoding.ASCII.GetBytes((done ? "done" : "closed") + "\n"));
                Code = done ? 0 : 1;
            }
            ExitLoop();
        }

        /// The web view failed or is stuck: say why in one line, hide the window at once, and leave the loop so Cleanup runs.
        public void Fail(string line, int code)
        {
            if (failed) return;
            failed = true;
            closing = true;
            Code = code;
            try { if (watchdog != null) watchdog.Stop(); } catch (Exception) { }
            try { if (doneTimer != null) doneTimer.Stop(); } catch (Exception) { }
            Out.Err(line);
            HidePopups();
            try { Hide(); } catch (Exception) { }
            FinishClose();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (closing) { e.Cancel = true; return; }
            closing = true;
            if (!done && state != "page loaded") earlyClose = true;
            try { if (watchdog != null) watchdog.Stop(); } catch (Exception) { }
            try { if (doneTimer != null) doneTimer.Stop(); } catch (Exception) { }
            HidePopups();
            try { Hide(); } catch (Exception) { }
            if (HasPendingStartup())
            {
                earlyClose = true;
                e.Cancel = true;
                FinishClose();
                return;
            }
            PopupForm[] ps = popups.ToArray();
            shut.Prepare(web, PopupWebs(ps));
            base.OnFormClosing(e);
        }

        public void Begin()
        {
            startup = StartAsync();
        }

        /// The window shows at once, the web view starts after it. A web view that is not ready in 20 seconds ends the process with 70.
        async Task StartAsync()
        {
            try
            {
                WebHost.Place(this, 480, 720);
                web = new WebView2();
                web.Dock = DockStyle.Fill;
                Controls.Add(web);
                ActiveControl = web;                   // the keys go to the page (Ctrl+V pastes the emailed code)
                Show();
                WebHost.Front(this);
                watchdog = new System.Windows.Forms.Timer();
                watchdog.Interval = 20000;
                watchdog.Tick += delegate { if (!closing) Fail("claw signin: the web view is not ready after 20 seconds (" + state + ")", 70); };
                watchdog.Start();
                if (closing || IsDisposed) return;
                // the session lives in this folder only: it is deleted when the window is gone
                state = "creating the web view environment";
                CoreWebView2EnvironmentOptions options = new CoreWebView2EnvironmentOptions();
                options.AdditionalBrowserArguments = WebHost.BrowserArguments();
                env = await CoreWebView2Environment.CreateAsync(null, dataDir, options);
                shut.Attach(env);
                if (closing || IsDisposed) return;
                state = "creating the web view";
                shut.MarkControllerStarting();
                await web.EnsureCoreWebView2Async(env);
                shut.Note(web);
                if (closing || IsDisposed) return;
                watchdog.Stop();
                state = "loading the page";
                CoreWebView2 core = web.CoreWebView2;
                core.Settings.IsStatusBarEnabled = false;
                core.NewWindowRequested += OnNewWindow;
                core.NavigationCompleted += OnNavigated;
                core.ProcessFailed += delegate (object s, CoreWebView2ProcessFailedEventArgs e)
                {
                    Out.Err("claw signin: a web view process failed (" + e.ProcessFailedKind + ", " + e.Reason + ", exit code " + e.ExitCode + ")");
                };
                WebHost.Trace("navigate to " + url);
                core.Navigate(url);
                web.Focus();
                string want = Environment.GetEnvironmentVariable("KEYCONDOM_TEST_PRESS");
                if (!string.IsNullOrEmpty(want)) Press(want);
            }
            catch (Exception ex)
            {
                shut.Note(web);
                // the window was closed while the web view was starting: a normal close (the form says "closed", exit 1)
                if (closing || IsDisposed) return;
                Fail("claw signin: the web view did not start (" + ex.GetType().Name + ": " + ex.Message + ")", WebHost.NoRuntime);
            }
        }

        // tests: press the button or link with this text, 8 seconds after the start
        async void Press(string want)
        {
            try
            {
                await Task.Delay(8000);
                if (closing || IsDisposed || web == null || web.CoreWebView2 == null) return;
                string js = "(()=>{const b=[...document.querySelectorAll('button,a')].find(e=>e.innerText.includes(" + Out.Json(want) + "));if(b){b.click();return 'pressed'}return [...document.querySelectorAll('button,a')].map(e=>e.innerText).join(' | ')})()";
                string r = await web.CoreWebView2.ExecuteScriptAsync(js);
                Out.Err("claw signin test: " + r);
            }
            catch (Exception ex) { Out.Err("claw signin test: " + ex.Message); }
        }

        // the page is /embed/done: wait 0.6 seconds, then end with done
        void OnNavigated(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            WebHost.Trace("navigation completed: " + e.IsSuccess + " " + e.WebErrorStatus + " " + web.CoreWebView2.Source);
            if (!e.IsSuccess) Out.Err("claw signin: a page did not load (" + e.WebErrorStatus + ")");
            if (e.IsSuccess) state = "page loaded";
            if (done || !e.IsSuccess) return;
            Uri u;
            if (!Uri.TryCreate(web.CoreWebView2.Source, UriKind.Absolute, out u)) return;
            if (!u.AbsolutePath.StartsWith("/embed/done", StringComparison.Ordinal)) return;
            done = true;
            doneTimer = new System.Windows.Forms.Timer();
            doneTimer.Interval = 600;
            doneTimer.Tick += delegate { doneTimer.Stop(); Close(); };
            doneTimer.Start();
        }

        // The Google and GitHub buttons open a small window. It is a window of this program: no browser opens.
        async void OnNewWindow(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            if (closing) { e.Handled = true; return; }
            CoreWebView2Deferral deferral = e.GetDeferral();
            e.Handled = true;
            PopupForm p = null;
            try
            {
                p = new PopupForm();
                WebHost.Place(p, 500, 680);
                p.Controls.Add(p.web);
                p.ActiveControl = p.web;
                popups.Add(p);
                p.FormClosed += delegate { popups.Remove(p); };     // a person who closes it does not end the sign-in
                p.Show();
                WebHost.Front(p);
                shut.MarkControllerStarting();
                Task init = p.web.EnsureCoreWebView2Async(env);
                popupStarts.Add(init);
                try { await init; }
                finally { popupStarts.Remove(init); }
                shut.Note(p.web);
                if (closing || IsDisposed || p.IsDisposed)
                {
                    popups.Remove(p);
                    try { p.Hide(); } catch (Exception) { }
                    try { p.web.Dispose(); } catch (Exception) { }
                    try { p.Dispose(); } catch (Exception) { }
                    return;
                }
                p.web.CoreWebView2.NewWindowRequested += OnNewWindow;
                p.web.CoreWebView2.WindowCloseRequested += delegate { p.Close(); };   // the page closes it when it is done
                e.NewWindow = p.web.CoreWebView2;
            }
            catch (Exception)
            {
                if (p != null)
                {
                    shut.Note(p.web);
                    popups.Remove(p);
                    try { p.Hide(); } catch (Exception) { }
                    try { p.web.Dispose(); } catch (Exception) { }
                    try { p.Dispose(); } catch (Exception) { }
                }
            }
            finally { try { deferral.Complete(); } catch (Exception) { } }
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            base.OnFormClosed(e);
            foreach (PopupForm p in popups.ToArray()) { try { p.Hide(); p.Close(); } catch (Exception) { } }
            try { Hide(); } catch (Exception) { }
            FinishClose();
        }

        public void Cleanup()
        {
            if (cleaned) return;
            cleaned = true;
            Stopwatch total = Stopwatch.StartNew();
            try { if (watchdog != null) { watchdog.Stop(); watchdog.Dispose(); watchdog = null; } } catch (Exception) { }
            try { if (doneTimer != null) { doneTimer.Stop(); doneTimer.Dispose(); doneTimer = null; } } catch (Exception) { }
            HidePopups();
            try { if (!IsDisposed) Hide(); } catch (Exception) { }
            if (!failed && HasPendingStartup())
            {
                while (HasPendingStartup() && total.ElapsedMilliseconds < 4000)
                {
                    try { Application.DoEvents(); } catch (Exception) { }
                    shut.Scan();
                    if (!HasPendingStartup()) break;
                    Thread.Sleep(15);
                }
                try { Application.DoEvents(); } catch (Exception) { }
            }
            PopupForm[] ps = popups.ToArray();
            WebView2[] ws = PopupWebs(ps);
            popups.Clear();
            shut.Shutdown(this, web, ps, ws, total, failed);
            web = null;
            env = null;
            WebHost.DeleteDir(dataDir, delegate { shut.Reap(250); }, total, earlyClose || failed);
        }
    }

    // ------------------------------------------------------------ main

    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            Native.MakeDpiAware();
            string cmd = args.Length > 0 ? args[0] : "";
            if (cmd != "daemon") Out.Init();
            try
            {
                switch (cmd)
                {
                    case "daemon": return Overlay.Run();
                    case "rect": return Ax.CmdRect();
                    case "fields": return Ax.CmdFields();
                    case "focus": if (args.Length > 1) return Ax.CmdFocus(args[1]); break;
                    case "raise": if (args.Length > 1) return Ax.CmdRaise(args[1], args.Length > 2 ? args[2] : ""); break;
                    case "value": if (args.Length > 1) return Ax.CmdValue(args[1]); break;
                    case "pastekey": return Ax.PasteKey();
                    case "trust": Out.Emit(Out.Dict("trusted", true)); return 0;
                    case "clipget": return Clip.Get();
                    case "clipset": return Clip.Set();
                    case "clipclear": return Clip.Clear();
                    case "ancestors": if (args.Length > 1) return Procs.Ancestors(args[1]); break;
                    case "frames": if (args.Length > 1) return Frames.Run(args[1]); break;
                    case "app": return WebApp.Run();
                    case "open": return WebApp.Open();
                    case "webview": return WebHost.Cmd();
                    case "signin": if (args.Length > 1) return SignIn.Run(args[1]); break;
                }
            }
            catch (Exception e)
            {
                Out.Err("claw: " + e.GetType().Name + ": " + e.Message);
                return 1;
            }
            Out.Err("usage: claw daemon|rect|fields|focus <sel>|raise <app> [pids]|value <sel>|pastekey|trust|clipget|clipset|clipclear|ancestors <pid>|frames <dir>|app|open|webview|signin <url>");
            return 64;
        }
    }
}
