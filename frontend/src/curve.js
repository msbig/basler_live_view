// One-sided, shape-preserving endpoint derivative for PCHIP.
function endpoint(h, nextH, slope, nextSlope) {
  const d = ((2*h + nextH)*slope - h*nextSlope) / (h + nextH);
  if (d*slope <= 0) return 0;
  return Math.sign(slope)*Math.min(Math.abs(d), 3*Math.abs(slope));
}

export function makeCurve(points, mode) {
  const segments = points.slice(1).map(([x1,y1], i) => {
    const [x,y] = points[i];
    const h = x1-x;
    return {x,y,x1,y1,h,s:(y1-y)/h};
  });
  const smooth = mode === 'pchip' && segments.length > 1;
  if (smooth) {
    const first = segments[0], second = segments[1];
    const last = segments.at(-1), prev = segments.at(-2);
    first.left = endpoint(first.h, second.h, first.s, second.s);
    last.right = endpoint(last.h, prev.h, last.s, prev.s);
    for (let i=1; i<segments.length; i++) {
      const a = segments[i-1], b = segments[i];
      const w1 = 2*b.h + a.h, w2 = b.h + 2*a.h;
      // Flat intervals and local extrema have horizontal tangents.
      a.right = b.left = a.s*b.s <= 0 ? 0 : (w1+w2)/(w1/a.s+w2/b.s);
    }
  }
  function sample(count) {
    let i = 0;
    return Array.from({length:count}, (_,k) => {
      const input = k*255/(count-1);
      while (input > segments[i].x1) i++;
      const {x,y,x1,y1,h,left,right} = segments[i];
      if (input === x1) return y1;
      if (!smooth) return y+(y1-y)*(input-x)/h;
      const t = (input-x)/h, u = 1-t;
      const value = y+(y1-y)*t*t*(1+2*u)+h*t*u*(u*left-t*right);
      return Math.max(Math.min(y,y1), Math.min(Math.max(y,y1),value));
    });
  }
  // Convert Hermite tangents to exact cubic Bézier handles for SVG.
  function path(project) {
    return 'M'+project(...points[0])+segments.map(({x,y,x1,y1,h,left,right}) =>
      smooth ? ' C'+project(x+h/3,y+h*left/3)+' '+project(x1-h/3,y1-h*right/3)+' '+project(x1,y1)
             : ' L'+project(x1,y1)
    ).join('');
  }
  return {sample,path};
}
