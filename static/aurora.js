// A single full-screen triangle. The film grain stays still as the folds move through it.
(() => {
  const canvas = document.getElementById('aurora');
  if (!canvas) return;
  const gl = canvas.getContext('webgl', { alpha:false, depth:false, antialias:false, powerPreference:'low-power' });
  if (!gl) {canvas.classList.add('still');return;}
  const program = gl.createProgram();
  function attach(type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader,source);
    gl.compileShader(shader);
    gl.attachShader(program,shader);
    gl.deleteShader(shader);
  }
  attach(gl.VERTEX_SHADER, `
    attribute vec2 point;
    void main(){ gl_Position=vec4(point,0.,1.); }
  `);
  attach(gl.FRAGMENT_SHADER, `
    precision highp float;
    uniform vec2 size;
    uniform float t;
    float hash(vec2 p){
      vec3 q = fract(vec3(p.xyx)*vec3(.1031,.103,.0973));
      q += dot(q,q.yzx+33.33);
      return fract((q.x+q.y)*q.z);
    }
    float dust(vec2 xy, float spacing, float speed) {
      vec2 p = (xy+vec2(-.37,1.)*t*speed)/spacing;
      vec2 cell=floor(p);
      float v=hash(cell);
      vec2 offset=vec2(hash(cell+17.),hash(cell-7.))*.84+.08;
      float d=length(fract(p)-offset)*spacing;
      return smoothstep(.5,.99,v)*exp(-d*d/(.42+1.9*v));
    }
    void main(){
      vec2 px=gl_FragCoord.xy, uv=px/size;
      float x=uv.x, y=uv.y;
      float phase=t*.115;
      float drift=.041*sin(phase*1.35+x*4.)+.025*cos(x*8.-phase);
      float bend=.082*sin(x*5.7-phase*.6)+.026*sin(x*13.4+phase);
      float h=y-.21-.46*x-drift-bend;
      float warp=h+.055*sin(h*9.+x*6.+phase)+.032*sin(x*15.-h*12.-phase);
      float ribbon=.09*exp(-abs(warp)*10.)+.048*exp(-abs(warp-.055)*17.);
      float fold=warp-.085-.036*sin(x*11.+phase);
      ribbon+=.115*exp(-abs(fold)*105.)+.06*exp(-abs(warp+.084)*95.);
      float arc=y-.11+.16*sin(x*4.8+.6+phase*.6)-.04*cos(x*12.-phase);
      ribbon+=.048*exp(-abs(arc)*22.)+.08*exp(-abs(arc+.022)*140.);
      float grain=hash(px);
      float light=ribbon*(.19+2.55*grain*grain*grain)*(.37+.63*smoothstep(.22,.96,x));
      light+=.025*exp(-abs(h)*4.)+.009*grain;
      ${document.body.classList.contains('account') ? '' : 'light+=.55*dust(px,104.,5.)+.27*dust(px,64.,2.6);'}
      gl_FragColor=vec4(vec3(light),1.);
    }
  `);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program,gl.LINK_STATUS)) {canvas.classList.add('still');return;}
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
  const point=gl.getAttribLocation(program,'point');
  gl.enableVertexAttribArray(point);
  gl.vertexAttribPointer(point,2,gl.FLOAT,false,0,0);
  const time=gl.getUniformLocation(program,'t');
  const size=gl.getUniformLocation(program,'size');
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  let elapsed=0, last=0, timer;
  function paint() {
    clearTimeout(timer);
    const now=performance.now();
    elapsed+=Math.min(.1,(now-last)/1000);
    last=now;
    gl.uniform1f(time,elapsed);
    gl.drawArrays(gl.TRIANGLES,0,3);
    if (!document.hidden && !reduce.matches) {
      timer=setTimeout(paint,55);
    }
  }
  function resize(){
    const ratio=Math.min(devicePixelRatio,1.5,1800/innerWidth,1200/innerHeight);
    canvas.width=Math.round(innerWidth*ratio);
    canvas.height=Math.round(innerHeight*ratio);
    gl.viewport(0,0,canvas.width,canvas.height);
    gl.uniform2f(size,canvas.width,canvas.height);
    paint();
  }
  resize();
  window.addEventListener('resize',resize);
  document.addEventListener('visibilitychange',paint);
  reduce.addEventListener('change',paint);
  new MutationObserver(paint).observe(document.body,{attributes:true,attributeFilter:['class']});
})();
