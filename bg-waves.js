(function () {
  var FS = [
    'precision highp float;',
    'uniform vec2 r; uniform float t, s;',
    'float h(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}',
    'float n(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(h(i),h(i+vec2(1,0)),f.x),mix(h(i+vec2(0,1)),h(i+vec2(1,1)),f.x),f.y);}',
    // one silk fold: sharp bright crest, long soft tail on one side
    'float fold(vec2 p,float off,float k){',
    '  float y=off+.22*sin(p.x*1.7+k+s*.9)+.34*(n(vec2(p.x*1.3+k,s*.35+t*.025))-.5)+.05*n(vec2(p.x*7.+k,t*.05));',
    '  float d=p.y-y;',
    '  float tail=(d<0.?exp(d*7.):exp(-d*38.))+.7*exp(-d*d*2500.);',
    '  return tail*(.35+.65*smoothstep(.15,.85,n(vec2(p.x*1.1-k,k+s*.2))));',
    '}',
    'float flakes(vec2 px,float cell,float speed,float size){',
    '  vec2 p=px+vec2(sin(t*.15)*20.,t*speed-s*cell*2.2);',
    '  vec2 i=floor(p/cell),f=fract(p/cell);',
    '  if(h(i+7.)<.55) return 0.;',
    '  vec2 c=.15+.7*vec2(h(i),h(i+3.));',
    '  return smoothstep(size,size*.2,length((f-c)*cell))*(.3+.7*h(i+11.));',
    '}',
    'void main(){',
    '  vec2 px=gl_FragCoord.xy; vec2 uv=px/r.y;',
    '  mat2 m=mat2(.94,.34,-.34,.94); vec2 p=m*uv;',
    '  p.y+=.12*sin(p.x*2.3-s*1.4)+.08*n(uv*2.+s*.3);',
    '  float a=fold(p,.42-s*.10,1.3)+.8*fold(p,.05+s*.14,4.7)+.55*fold(p,-.35+s*.06,8.1)+.45*fold(p,.85-s*.18,12.4);',
    '  float g=h(floor(px/1.5));\n  float lines=.72+.28*sin((p.y+.18*n(p*2.2+t*.03))*190.);',
    '  float dust=a*lines*(.06+.46*pow(g,4.));',
    '  float snow=flakes(px,170.,14.,3.6)*.75+flakes(px,95.,9.,2.)*.45;',
    '  gl_FragColor=vec4(vec3(.004)+dust*vec3(.72,.88,1.12)+vec3(snow),1.);',
    '}'
  ].join('\n');

  function start(cv) {
    cv.__bg = true;
    var gl = cv.getContext('webgl');
    if (!gl) return;
    var prog = gl.createProgram();
    [[gl.VERTEX_SHADER, 'attribute vec2 a;void main(){gl_Position=vec4(a,0,1);}'], [gl.FRAGMENT_SHADER, FS]].forEach(function (x) {
      var sh = gl.createShader(x[0]);
      gl.shaderSource(sh, x[1]);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) console.error(gl.getShaderInfoLog(sh));
      gl.attachShader(prog, sh);
    });
    gl.linkProgram(prog);
    gl.useProgram(prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(prog, 'a');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    var ur = gl.getUniformLocation(prog, 'r'), ut = gl.getUniformLocation(prog, 't'), us = gl.getUniformLocation(prog, 's');
    var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var smooth = 0;
    function frame(now) {
      if (!cv.isConnected) return;
      var w = cv.clientWidth, h = cv.clientHeight;
      if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; gl.viewport(0, 0, w, h); }
      var y = window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0;
      smooth += (y / 900 - smooth) * 0.08;
      gl.uniform2f(ur, w, h);
      gl.uniform1f(ut, still ? 0 : now / 1000);
      gl.uniform1f(us, smooth);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  function find() {
    var list = document.querySelectorAll('canvas.snowbg');
    for (var i = 0; i < list.length; i++) if (!list[i].__bg) start(list[i]);
    requestAnimationFrame(find);
  }
  requestAnimationFrame(find);
})();
