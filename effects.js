(() => {
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  document.documentElement.classList.add("js-ready");

  initChrome();
  initOuroborosCanvas();
  initTeaserVideo();
  initReveals();
  initStatement();
  initSpotlight();
  initCopyBibtex();

  /* ── 1. Top Scroll Thread, Morphing Pill Navbar & Scroll-Spy ── */
  function initChrome() {
    const bar = document.getElementById("scroll-thread-bar");
    const header = document.getElementById("site-header");
    const navLinks = Array.from(document.querySelectorAll("[data-nav-link]"));
    const sections = navLinks
      .map((link) => ({
        id: link.dataset.navLink,
        link,
        el: document.getElementById(link.dataset.navLink),
      }))
      .filter((item) => item.el);

    let rafId = 0;
    const updateScroll = () => {
      rafId = 0;
      const doc = document.documentElement;
      const maxScroll = Math.max(1, doc.scrollHeight - window.innerHeight);
      const progress = Math.min(1, Math.max(0, window.scrollY / maxScroll));
      if (bar) bar.style.transform = `scaleX(${progress.toFixed(4)})`;
      if (header) header.classList.toggle("is-stuck", window.scrollY > 44);
      if (!reducedMotion.matches) {
        const driftX = Math.sin(progress * Math.PI * 2) * 38;
        const driftY = Math.cos(progress * Math.PI * 2) * 28;
        doc.style.setProperty("--ambient-x", `${driftX.toFixed(1)}px`);
        doc.style.setProperty("--ambient-y", `${driftY.toFixed(1)}px`);
      }
    };

    const onScroll = () => {
      if (!rafId) rafId = requestAnimationFrame(updateScroll);
    };

    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll, { passive: true });
    updateScroll();

    if ("IntersectionObserver" in window && sections.length) {
      const visible = new Map();
      const observer = new IntersectionObserver(
        (entries) => {
          entries.forEach((entry) => {
            if (entry.isIntersecting) visible.set(entry.target.id, entry.intersectionRatio);
            else visible.delete(entry.target.id);
          });
          let activeId = null;
          let bestRatio = -1;
          visible.forEach((ratio, id) => {
            if (ratio > bestRatio) {
              bestRatio = ratio;
              activeId = id;
            }
          });
          if (activeId) {
            navLinks.forEach((link) => {
              link.classList.toggle("is-active", link.dataset.navLink === activeId);
            });
          } else if (window.scrollY < 260) {
            navLinks.forEach((link) => link.classList.remove("is-active"));
          }
        },
        { rootMargin: "-22% 0px -56% 0px", threshold: [0.05, 0.25, 0.5] }
      );
      sections.forEach(({ el }) => observer.observe(el));
    }
  }

  /* ── 2. 3D Sculptural Glass-Porcelain Ouroboros (Modeled on logo_boros.png) ── */
  function initOuroborosCanvas() {
    const canvas = document.getElementById("ouroboros-canvas");
    const stage = document.getElementById("hero-stage");
    const heroInner = document.getElementById("hero-inner");
    if (!canvas || !stage) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let width = 0;
    let height = 0;
    let dpr = 1;
    let rx = 460;
    let ry = 245;
    let perimeter = 2280;
    let centerX = 0;
    let centerY = 0;
    let scaleUnit = 1;
    let inView = true;
    let rafId = 0;
    let time = 0;
    let lastTs = 0;

    const pointer = { tx: 0, ty: 0, x: 0, y: 0 };

    // Preload crisp 2x artist-drawn serpent head extracted from assets/logo.png
    const headImg = new Image();
    let headReady = false;
    headImg.onload = () => {
      headReady = true;
      if (reducedMotion.matches) drawFrame(0, 0.5);
    };
    headImg.src = "assets/boros_head.png";

    // Exact measured anchor coordinates in 216x152 assets/boros_head.png sprite space
    const HEAD_ANCHOR_X = 188;
    const HEAD_ANCHOR_Y = 85;
    const HEAD_HALF_H = 43;
    const HEAD_MOUTH_X = 56;
    const HEAD_MOUTH_Y = 82;

    // 7 serene micro-sparkles hovering only around the mouth-to-tail absorption junction
    const mouthSparkles = Array.from({ length: 7 }, (_, i) => ({
      phase: i / 7,
      spread: ((i * 37) % 10 - 4.5) * 2.1,
      zSpread: ((i * 53) % 10 - 4.5) * 1.6,
      size: 1.05 + (i % 3) * 0.24,
    }));

    function ellipsePerimeter(a, b) {
      // Ramanujan's accurate approximation for ellipse circumference
      const h = Math.pow(a - b, 2) / Math.pow(a + b, 2);
      return Math.PI * (a + b) * (1 + (3 * h) / (10 + Math.sqrt(4 - 3 * h)));
    }

    function measure() {
      const rect = stage.getBoundingClientRect();
      width = Math.max(320, Math.round(rect.width));
      height = Math.max(420, Math.round(rect.height));
      dpr = Math.min(window.devicePixelRatio || 1, 2);

      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;

      centerX = width * 0.5;
      centerY = height * 0.52;

      if (heroInner) {
        const inner = heroInner.getBoundingClientRect();
        const padX = width < 700 ? 28 : 88;
        const padY = width < 700 ? 28 : 54;
        const targetRx = inner.width * 0.5 + padX;
        const targetRy = inner.height * 0.5 + padY;
        rx = Math.min(Math.max(targetRx, width * 0.35), Math.min(width * 0.46, 560));
        ry = Math.min(Math.max(targetRy, height * 0.35), Math.min(height * 0.44, 300));
      } else {
        rx = Math.min(width * 0.43, 530);
        ry = Math.min(height * 0.4, 275);
      }
      perimeter = ellipsePerimeter(rx, ry);
      scaleUnit = Math.max(0.7, Math.min(1.06, width / 1180));
    }

    function project(x, y, z, rotX, rotY) {
      const cosY = Math.cos(rotY);
      const sinY = Math.sin(rotY);
      const x1 = x * cosY + z * sinY;
      const z1 = -x * sinY + z * cosY;

      const cosX = Math.cos(rotX);
      const sinX = Math.sin(rotX);
      const y2 = y * cosX - z1 * sinX;
      const z2 = y * sinX + z1 * cosX;

      const fov = 1320;
      const scale = fov / (fov - z2);
      return {
        x: centerX + x1 * scale,
        y: centerY + y2 * scale,
        z: z2,
        scale,
      };
    }

    // Twist-free clockwise orbit around Hero center:
    // +tangent points clockwise (toward approaching tail tip);
    // +normal points radially outward (lower jaw); -normal points inward (arched brow, eye, fang).
    function spineFrame(s, tPhase) {
      const wrapS = ((s % 1) + 1) % 1;
      const theta = -Math.PI * 0.5 + wrapS * Math.PI * 2;
      const x = rx * Math.cos(theta);
      const y = ry * Math.sin(theta);
      const z = 20 * Math.sin(2 * theta - tPhase * 0.22);

      // Analytical tangent for smooth clockwise curve
      let tx = -rx * Math.sin(theta);
      let ty = ry * Math.cos(theta);
      const tLen = Math.hypot(tx, ty) || 1;
      tx /= tLen;
      ty /= tLen;

      // Outward radial normal in screen coords (Y down, clockwise)
      const nx = ty;
      const ny = -tx;
      return { x, y, z, tx, ty, nx, ny, theta, s: wrapS };
    }

    // Sculptural anatomical radius profile: u=0 at neck -> sleek subtle swell -> balanced tapered tail at u=1
    function bodyRadius(u) {
      const base = 13.5 * scaleUnit;
      if (u < 0.20) {
        const w = u / 0.20;
        return base * (0.94 + 0.10 * Math.sin(w * Math.PI * 0.5));
      }
      const v = (u - 0.20) / 0.80;
      // Sleek continuous taper that stays proportional into the open jaws
      return Math.max(2.4, base * (0.26 + 0.78 * (1 - Math.pow(v, 1.38))));
    }

    function cyclicDist(a, b) {
      const d = Math.abs(a - b);
      return Math.min(d, 1 - d);
    }

    // Exact porcelain daylight gradient starting at exact boros_head.png ink rgb(59, 104, 196)
    function bodyPalette(u, glow) {
      const mix = Math.min(1, u * 0.92);
      const baseR = 59 + (104 - 59) * Math.sin(mix * Math.PI * 0.78);
      const baseG = 104 - (16 * Math.sin(mix * Math.PI * 0.8));
      const baseB = 196 + (14 * Math.sin(mix * Math.PI));
      const r = Math.round(baseR + (38 - baseR) * glow * 0.5);
      const g = Math.round(baseG + (136 - baseG) * glow * 0.5);
      const b = Math.round(baseB + (224 - baseB) * glow * 0.5);
      return { r, g, b };
    }

    function drawFrame(t, headSOverride) {
      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);

      const rotY = pointer.x * 0.08 + Math.sin(t * 0.18) * 0.016;
      const rotX = -pointer.y * 0.065 + Math.cos(t * 0.15) * 0.014;

      // Calm, regal clockwise orbit (~34s/rev). Starts right at bottom-center (0.5) like logo.png!
      const headS = headSOverride !== undefined ? headSOverride : (0.5 + t * 0.029) % 1;

      // Head anchor & exact pure-rotation screen-space frame (det = +1, zero mirroring)
      const headFrame = spineFrame(headS, t);
      const neckRadBase = bodyRadius(0);
      const neckCenter = project(headFrame.x, headFrame.y, headFrame.z, rotX, rotY);
      const neckBehind = project(
        headFrame.x - headFrame.tx * 12,
        headFrame.y - headFrame.ty * 12,
        headFrame.z,
        rotX,
        rotY
      );
      let htx = neckCenter.x - neckBehind.x;
      let hty = neckCenter.y - neckBehind.y;
      const htLen = Math.hypot(htx, hty) || 1;
      htx /= htLen;
      hty /= htLen;
      const hnx = hty;
      const hny = -htx;

      // Match sprite scale EXACTLY to projected neck radius so top & bottom rails align at 0.0px step!
      const spriteScale = (neckRadBase * neckCenter.scale) / HEAD_HALF_H;

      // Exact screen-space mouth entry point between the upper and lower fangs
      const mDx = (HEAD_MOUTH_X - HEAD_ANCHOR_X) * spriteScale;
      const mDy = (HEAD_MOUTH_Y - HEAD_ANCHOR_Y) * spriteScale;
      const mouthX = neckCenter.x + (-htx * mDx + hnx * mDy);
      const mouthY = neckCenter.y + (-hty * mDx + hny * mDy);

      // Compute arc gap from neck back to exact mouth distance + 4px tuck inside the collar arc
      const neckTuckPx = 6 * scaleUnit;
      const headMouthDistPx = Math.hypot(mouthX - neckCenter.x, mouthY - neckCenter.y);
      const gapFrac = Math.min(0.11, Math.max(0.012, headMouthDistPx / Math.max(1, perimeter)));
      const tuckFrac = neckTuckPx / Math.max(1, perimeter);
      const bodySpan = 1 - gapFrac + tuckFrac;

      // Continuous absorption light wave traveling from tail -> swallowed by head -> down the scaled body
      const pulseU = (t * 0.14) % 1;

      const segs = 216;
      const crossCount = 7; // 3 staggered columns of elongated hexagonal honeycomb scales
      const rings = [];

      for (let i = 0; i <= segs; i += 1) {
        const u = i / segs; // 0 = slightly inside neck collar, 1 = pointed tail tip inside open jaws
        const s = headS + tuckFrac - u * bodySpan;
        const f = spineFrame(s, t);
        const rad = bodyRadius(u);

        // Smoothly steer the final 14% of the tail centerline right into the exact mouth opening (between fangs)
        let pullX = 0;
        let pullY = 0;
        let steerEase = 0;
        if (u > 0.86) {
          const e = (u - 0.86) / 0.14;
          steerEase = e * e * (3 - 2 * e);
        }

        const baseCenter = project(f.x, f.y, f.z, rotX, rotY);
        if (steerEase > 0) {
          pullX = (mouthX - baseCenter.x) * steerEase;
          pullY = (mouthY - baseCenter.y) * steerEase;
        }

        const pts = [];
        for (let j = 0; j < crossCount; j += 1) {
          const v = (j / (crossCount - 1)) * 2 - 1; // -1 (inward) .. +1 (outward)
          const archZ = Math.cos(v * Math.PI * 0.5) * rad * 0.82;
          const p = project(
            f.x + f.nx * v * rad,
            f.y + f.ny * v * rad,
            f.z + archZ,
            rotX,
            rotY
          );
          if (steerEase > 0) {
            p.x += pullX;
            p.y += pullY;
          }
          pts.push(p);
        }

        const dPulse = cyclicDist(u, pulseU);
        const waveGlow = Math.exp(-(dPulse * dPulse) / (2 * 0.085 * 0.085));
        const glow = Math.min(1, waveGlow * 0.82);
        const tailFade = u <= 0.62 ? 1 : Math.pow(Math.max(0, 1 - (u - 0.62) / 0.38), 1.4);

        rings.push({ u, f, rad, pts, glow, tailFade });
      }

      const globalOpacity = 0.62;

      // ── 1. Soft Studio Aura Centered at the Open Mouth / Tail Absorption Junction ──
      const auraR = 34 * scaleUnit;
      const aura = ctx.createRadialGradient(mouthX, mouthY, 0, mouthX, mouthY, auraR);
      aura.addColorStop(0, `rgba(62, 142, 228, ${(0.22 * globalOpacity).toFixed(3)})`);
      aura.addColorStop(0.55, `rgba(104, 92, 206, ${(0.08 * globalOpacity).toFixed(3)})`);
      aura.addColorStop(1, "rgba(104, 92, 206, 0)");
      ctx.beginPath();
      ctx.arc(mouthX, mouthY, auraR, 0, Math.PI * 2);
      ctx.fillStyle = aura;
      ctx.fill();

      // ── 2. Translucent Porcelain-Glass Cylindrical Body Fill ──
      for (let i = 0; i < segs; i += 1) {
        const r0 = rings[i];
        const r1 = rings[i + 1];
        const fade = r0.tailFade * globalOpacity;
        if (fade <= 0.004) continue;
        const { r, g, b } = bodyPalette(r0.u, r0.glow);
        const bodyFade = (0.82 + 0.18 * (1 - r0.u * 0.45)) * fade;

        ctx.beginPath();
        ctx.moveTo(r0.pts[0].x, r0.pts[0].y);
        ctx.lineTo(r1.pts[0].x, r1.pts[0].y);
        ctx.lineTo(r1.pts[crossCount - 1].x, r1.pts[crossCount - 1].y);
        ctx.lineTo(r0.pts[crossCount - 1].x, r0.pts[crossCount - 1].y);
        ctx.closePath();

        const bandGrad = ctx.createLinearGradient(
          r0.pts[0].x, r0.pts[0].y,
          r0.pts[crossCount - 1].x, r0.pts[crossCount - 1].y
        );
        const edgeA = (0.09 + 0.11 * r0.glow) * bodyFade;
        bandGrad.addColorStop(0, `rgba(${r}, ${g}, ${b}, ${edgeA.toFixed(3)})`);
        bandGrad.addColorStop(0.42, `rgba(251, 252, 255, ${((0.58 + 0.14 * r0.glow) * fade).toFixed(3)})`);
        bandGrad.addColorStop(0.58, `rgba(251, 252, 255, ${((0.5 + 0.12 * r0.glow) * fade).toFixed(3)})`);
        bandGrad.addColorStop(1, `rgba(${r}, ${g}, ${b}, ${(edgeA * 1.08).toFixed(3)})`);
        ctx.fillStyle = bandGrad;
        ctx.fill();
      }

      // ── 3. Crisp Staggered Hexagonal Honeycomb Scales (Matching assets/logo.png!) ──
      // Outer continuous silhouette rails (matching boros_head.png stroke weight cleanly)
      for (let i = 0; i < segs; i += 1) {
        const r0 = rings[i];
        const r1 = rings[i + 1];
        const railA = Math.min(0.88, 0.42 + 0.42 * r0.glow) * r0.tailFade * globalOpacity;
        if (railA <= 0.004) continue;
        const { r, g, b } = bodyPalette(r0.u, r0.glow);
        [0, crossCount - 1].forEach((edgeIdx) => {
          ctx.beginPath();
          ctx.moveTo(r0.pts[edgeIdx].x, r0.pts[edgeIdx].y);
          ctx.lineTo(r1.pts[edgeIdx].x, r1.pts[edgeIdx].y);
          ctx.strokeStyle = `rgba(${r}, ${g}, ${b}, ${railA.toFixed(3)})`;
          ctx.lineWidth = 1.28 + 0.42 * r0.glow;
          ctx.stroke();
        });
      }

      // Staggered elongated hexagonal honeycomb lattice across the 6 inner intervals
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      for (let i = 0; i < segs - 2; i += 2) {
        const r0 = rings[i];
        const r1 = rings[i + 1];
        const r2 = rings[i + 2];
        const u = r0.u;
        if (u > 0.98) continue;
        const hexA = (0.3 + 0.4 * r0.glow) * r0.tailFade * globalOpacity;
        if (hexA <= 0.004) continue;
        const { r, g, b } = bodyPalette(u, r0.glow);
        const parity = (i / 2) % 2;

        ctx.beginPath();
        if (parity === 0) {
          // Longitudinal ribs on columns 1, 3, 5 + diagonal chevron connectors spanning i -> i+1
          [1, 3, 5].forEach((c) => {
            ctx.moveTo(r0.pts[c].x, r0.pts[c].y);
            ctx.lineTo(r1.pts[c].x, r1.pts[c].y);
          });
          // Diagonal shoulders connecting to staggered columns 0, 2, 4, 6
          ctx.moveTo(r1.pts[1].x, r1.pts[1].y);
          ctx.lineTo(r2.pts[0].x, r2.pts[0].y);
          ctx.moveTo(r1.pts[1].x, r1.pts[1].y);
          ctx.lineTo(r2.pts[2].x, r2.pts[2].y);
          ctx.moveTo(r1.pts[3].x, r1.pts[3].y);
          ctx.lineTo(r2.pts[2].x, r2.pts[2].y);
          ctx.moveTo(r1.pts[3].x, r1.pts[3].y);
          ctx.lineTo(r2.pts[4].x, r2.pts[4].y);
          ctx.moveTo(r1.pts[5].x, r1.pts[5].y);
          ctx.lineTo(r2.pts[4].x, r2.pts[4].y);
          ctx.moveTo(r1.pts[5].x, r1.pts[5].y);
          ctx.lineTo(r2.pts[6].x, r2.pts[6].y);
        } else {
          // Longitudinal ribs on columns 2, 4 + diagonal chevron connectors spanning i+1 -> i+2
          [2, 4].forEach((c) => {
            ctx.moveTo(r0.pts[c].x, r0.pts[c].y);
            ctx.lineTo(r1.pts[c].x, r1.pts[c].y);
          });
          ctx.moveTo(r1.pts[0].x, r1.pts[0].y);
          ctx.lineTo(r2.pts[1].x, r2.pts[1].y);
          ctx.moveTo(r1.pts[2].x, r1.pts[2].y);
          ctx.lineTo(r2.pts[1].x, r2.pts[1].y);
          ctx.moveTo(r1.pts[2].x, r1.pts[2].y);
          ctx.lineTo(r2.pts[3].x, r2.pts[3].y);
          ctx.moveTo(r1.pts[4].x, r1.pts[4].y);
          ctx.lineTo(r2.pts[3].x, r2.pts[3].y);
          ctx.moveTo(r1.pts[4].x, r1.pts[4].y);
          ctx.lineTo(r2.pts[5].x, r2.pts[5].y);
          ctx.moveTo(r1.pts[6].x, r1.pts[6].y);
          ctx.lineTo(r2.pts[5].x, r2.pts[5].y);
        }
        ctx.strokeStyle = `rgba(${r}, ${g}, ${b}, ${hexA.toFixed(3)})`;
        ctx.lineWidth = 0.85 + 0.3 * r0.glow;
        ctx.stroke();
      }

      // ── 4. Serene Micro-Sparkles Right Around the Tail-Entering-Mouth Absorption Zone ──
      for (let i = 0; i < mouthSparkles.length; i += 1) {
        const sp = mouthSparkles[i];
        const prog = (sp.phase + t * 0.36) % 1;
        const along = (1 - prog) * 18 * scaleUnit;
        const off = sp.spread * (1 - prog * 0.85) * scaleUnit;
        const px = mouthX + htx * along + hnx * off;
        const py = mouthY + hty * along + hny * off;
        const env = Math.sin(prog * Math.PI);
        const alpha = 0.32 * env * globalOpacity;
        if (alpha <= 0.01) continue;

        ctx.beginPath();
        ctx.arc(px, py, sp.size * scaleUnit, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(38, 134, 222, ${alpha.toFixed(3)})`;
        ctx.fill();
      }

      // ── 5. Authentic Artist-Drawn Serpent Head (assets/boros_head.png, det = +1 Exact Collar Fit) ──
      if (headReady) {
        ctx.save();
        ctx.globalAlpha = 0.64;
        ctx.transform(-htx * spriteScale, -hty * spriteScale, hnx * spriteScale, hny * spriteScale, neckCenter.x, neckCenter.y);
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(headImg, -HEAD_ANCHOR_X, -HEAD_ANCHOR_Y);
        ctx.restore();
      }

      ctx.restore();
    }

    function loop(ts) {
      if (!inView || document.hidden) {
        rafId = 0;
        lastTs = 0;
        return;
      }
      if (!lastTs) lastTs = ts;
      const dt = Math.min(0.05, (ts - lastTs) / 1000);
      lastTs = ts;
      time += dt;

      pointer.x += (pointer.tx - pointer.x) * 0.05;
      pointer.y += (pointer.ty - pointer.y) * 0.05;

      drawFrame(time);
      rafId = requestAnimationFrame(loop);
    }

    function start() {
      measure();
      if (reducedMotion.matches) {
        drawFrame(0, 0.5);
        return;
      }
      if (!rafId && inView && !document.hidden) {
        lastTs = 0;
        rafId = requestAnimationFrame(loop);
      }
    }

    stage.addEventListener("pointermove", (event) => {
      if (reducedMotion.matches) return;
      const rect = stage.getBoundingClientRect();
      pointer.tx = ((event.clientX - rect.left) / rect.width - 0.5) * 2;
      pointer.ty = ((event.clientY - rect.top) / rect.height - 0.5) * 2;
    });

    stage.addEventListener("pointerleave", () => {
      pointer.tx = 0;
      pointer.ty = 0;
    });

    if ("IntersectionObserver" in window) {
      new IntersectionObserver(
        ([entry]) => {
          inView = entry.isIntersecting;
          if (inView) start();
        },
        { rootMargin: "120px 0px" }
      ).observe(stage);
    }

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && inView) start();
    });

    window.addEventListener("resize", () => {
      measure();
      if (reducedMotion.matches) drawFrame(0, 0.5);
    });

    reducedMotion.addEventListener("change", () => {
      if (reducedMotion.matches && rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
        drawFrame(0, 0.5);
      } else {
        start();
      }
    });

    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => {
        measure();
        if (reducedMotion.matches) drawFrame(0, 0.5);
      });
    }

    start();
  }

  /* ── 3. Hero Teaser Video Auto-Detect & Playback Controls ── */
  function initTeaserVideo() {
    const frame = document.getElementById("teaser-frame");
    const viewport = document.getElementById("teaser-viewport");
    const toggle = document.getElementById("teaser-toggle");
    const toggleLabel = toggle?.querySelector(".teaser-toggle-label");
    const progressBar = document.getElementById("teaser-progress-bar");
    const src = frame?.dataset.teaserSrc?.trim();
    if (!frame || !viewport || !src) return;

    const video = document.createElement("video");
    video.className = "teaser-video";
    video.muted = true;
    video.loop = true;
    video.playsInline = true;
    video.preload = "metadata";
    video.src = src;
    viewport.prepend(video);

    let userPaused = false;

    const showVideo = () => {
      frame.classList.remove("is-placeholder");
      frame.classList.add("has-video");
      if (toggle) toggle.hidden = false;
      if (!reducedMotion.matches && !userPaused) {
        video.play().catch(() => {});
      }
    };

    const showPlaceholder = () => {
      frame.classList.add("is-placeholder");
      frame.classList.remove("has-video");
      if (toggle) toggle.hidden = true;
    };

    video.addEventListener("loadeddata", showVideo);
    video.addEventListener("error", showPlaceholder);

    if (video.readyState >= 2) {
      showVideo();
    }

    video.addEventListener("timeupdate", () => {
      if (!progressBar || !video.duration) return;
      progressBar.style.transform = `scaleX(${Math.min(1, video.currentTime / video.duration).toFixed(4)})`;
    });

    const syncToggle = () => {
      if (!toggle || !toggleLabel) return;
      const paused = video.paused;
      toggleLabel.textContent = paused ? "Play" : "Pause";
      toggle.setAttribute("aria-label", paused ? "Play teaser video" : "Pause teaser video");
    };

    video.addEventListener("play", syncToggle);
    video.addEventListener("pause", syncToggle);

    if (toggle) {
      toggle.addEventListener("click", () => {
        if (video.paused) {
          userPaused = false;
          video.play().catch(() => {});
        } else {
          userPaused = true;
          video.pause();
        }
      });
    }

    if ("IntersectionObserver" in window) {
      new IntersectionObserver(
        ([entry]) => {
          if (!frame.classList.contains("has-video")) return;
          if (entry.isIntersecting && !userPaused && !reducedMotion.matches) {
            video.play().catch(() => {});
          } else {
            video.pause();
          }
        },
        { threshold: 0.25 }
      ).observe(frame);
    }
  }

  /* ── 4. Scroll-Triggered Reveals & Staggers ── */
  function initReveals() {
    const targets = document.querySelectorAll("[data-reveal], [data-stagger]");
    targets.forEach((el) => {
      if (el.hasAttribute("data-stagger")) {
        Array.from(el.children).forEach((child, idx) => {
          child.style.setProperty("--i", String(idx));
        });
      }
    });

    if (reducedMotion.matches || !("IntersectionObserver" in window)) {
      targets.forEach((el) => el.classList.add("is-in"));
      return;
    }

    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-in");
            observer.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.08, rootMargin: "0px 0px -40px 0px" }
    );

    targets.forEach((el) => observer.observe(el));
  }

  /* ── 5. Scroll-Scrubbed Word Illumination Statement ── */
  function initStatement() {
    const el = document.querySelector("[data-statement]");
    if (!el) return;

    const words = [];
    const wrapNodes = (node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        const parts = node.textContent.split(/(\s+)/);
        const frag = document.createDocumentFragment();
        parts.forEach((part) => {
          if (!part) return;
          if (/^\s+$/.test(part)) {
            frag.appendChild(document.createTextNode(part));
          } else {
            const span = document.createElement("span");
            span.className = "w";
            span.textContent = part;
            words.push(span);
            frag.appendChild(span);
          }
        });
        node.replaceWith(frag);
      } else if (node.nodeType === Node.ELEMENT_NODE) {
        Array.from(node.childNodes).forEach(wrapNodes);
      }
    };

    wrapNodes(el);
    if (!words.length) return;

    if (reducedMotion.matches) {
      words.forEach((w) => w.classList.add("is-lit"));
      return;
    }

    let rafId = 0;
    const update = () => {
      rafId = 0;
      const rect = el.getBoundingClientRect();
      const vh = window.innerHeight || 800;
      const start = vh * 0.88;
      const end = vh * 0.28;
      const progress = Math.min(1, Math.max(0, (start - rect.top) / Math.max(1, start - end)));
      const litCount = Math.round(progress * words.length);
      words.forEach((w, idx) => {
        w.classList.toggle("is-lit", idx < litCount);
      });
    };

    const schedule = () => {
      if (!rafId) rafId = requestAnimationFrame(update);
    };

    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule, { passive: true });
    update();
  }

  /* ── 6. Cursor-Tracking Radial Spotlight Cards ── */
  function initSpotlight() {
    const cards = document.querySelectorAll("[data-spot]");
    cards.forEach((card) => {
      card.addEventListener("pointermove", (event) => {
        const rect = card.getBoundingClientRect();
        card.style.setProperty("--mx", `${event.clientX - rect.left}px`);
        card.style.setProperty("--my", `${event.clientY - rect.top}px`);
      });
    });
  }

  /* ── 7. Embedded Icon-Only Copy BibTeX Button ── */
  function initCopyBibtex() {
    const btn = document.getElementById("copy-bibtex-btn");
    const code = document.getElementById("bibtex-code");
    if (!btn || !code) return;

    let resetTimer = 0;

    btn.addEventListener("click", async () => {
      const text = code.textContent.trim();
      let ok = false;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
          ok = true;
        }
      } catch {
        ok = false;
      }

      if (!ok) {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try {
          document.execCommand("copy");
          ok = true;
        } catch {
          ok = false;
        }
        ta.remove();
      }

      if (ok) {
        btn.classList.add("is-copied");
        btn.setAttribute("title", "Copied!");
        clearTimeout(resetTimer);
        resetTimer = setTimeout(() => {
          btn.classList.remove("is-copied");
          btn.setAttribute("title", "Copy BibTeX");
        }, 2000);
      }
    });
  }
})();
