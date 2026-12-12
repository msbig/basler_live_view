import test from 'node:test';
import assert from 'node:assert/strict';
import {makeCurve} from '../src/curve.js';

test('two points preserve identity and inversion at either resolution', () => {
  for (const mode of ['linear','pchip']) {
    for (const n of [256,4096]) {
      const values = makeCurve([[0,255],[255,0]],mode).sample(n);
      const identity = makeCurve([[0,0],[255,255]],mode).sample(n);
      values.forEach((v,i) => {
        assert.ok(Math.abs(v - (255-i*255/(n-1))) < 1e-10);
        assert.ok(Math.abs(identity[i]-i*255/(n-1)) < 1e-10);
      });
    }
  }
});

test('PCHIP follows a symmetric hump and linear mode preserves the old table', () => {
  const points = [[0,0],[120,120],[240,0],[255,0]];
  const smooth = makeCurve(points,'pchip');
  assert.equal(smooth.sample(256)[60],90);
  assert.equal(makeCurve(points,'linear').sample(256)[60],60);
  assert.match(smooth.path((x,y)=>[x,y].join(' ')),/ C/);
});

test('irregular controls, plateaus and turning points stay in bounds', () => {
  const points = [[0,0],[1,230],[15,230],[88,232],[210,1],[254,0],[255,255]];
  const curve = makeCurve(points,'pchip');
  const values = curve.sample(256);
  for (const [x,y] of points) assert.equal(values[x],y);
  let i=0;
  curve.sample(4096).forEach((v,k) => {
    while (k*255/4095 > points[i+1][0]) i++;
    const a=points[i][1], b=points[i+1][1];
    assert.ok(v>=Math.min(a,b) && v<=Math.max(a,b));
  });
});
