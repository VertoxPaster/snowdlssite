// A single full-screen triangle rendering animated gray frosted glass folds.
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
    // Two rounded, folded glass shells. Their projected height fields provide
    // continuous surface normals for studio reflections and tinted refraction.
    vec2 shellUV(vec2 p, float layer){
      float phase=t*.17;
      if(layer<.5){
        float x=p.x/1.15;
        float edge=.38+.075*sin(x*7.2+phase)+.045*cos(x*12.+phase*.6);
        float y=(p.y-edge)/.39;
        x+=.09*sin(y*2.+phase*.7);
        return vec2(x,y);
      }
      float x=p.x/1.22;
      float center=.14+.075*cos(x*2.9+phase*.6);
      float y=(p.y-center)/.43;
      x+=.095*sin(y*2.5-phase*.5);
      return vec2(x,y);
    }
    float coverage(vec2 q){
      return 1.-dot(q,q);
    }
    float surface(vec2 p,float layer){
      vec2 q=shellUV(p,layer);
      float r=sqrt(max(0.,coverage(q)));
      float phase=t*.17;
      float f=q.x*9.5+q.y*2.6+1.9*sin(q.y*3.3+q.x*2.6+phase);
      float g=q.x*6.2-q.y*4.4+1.25*sin(q.x*4.5-phase);
      if(layer>.5){
        f=atan(q.y+.55,q.x+.1)*7.5+length(q+vec2(.1,.55))*11.+phase;
        g=q.x*6.5+q.y*3.3+2.2*sin(q.y*3.2+phase);
      }
      float pleat=.052*sin(f)+.031*sin(g)+.016*cos(f*1.8);
      return r*(.24+pleat);
    }
    vec3 studio(vec3 r){
      // Long strip lights, an oversized softbox and a dark studio between them.
      float key=pow(max(0.,dot(r,normalize(vec3(-.72,.55,.3)))),24.);
      float fill=pow(max(0.,dot(r,normalize(vec3(.8,.32,.52)))),10.);
      float broad=pow(max(0.,dot(r,normalize(vec3(-.28,.85,.4)))),5.);
      float stripe=exp(-pow((r.x+.34-.18*r.y)/.075,2.))*smoothstep(-.2,.65,r.y);
      float strip2=exp(-pow((r.y-.45+.19*r.x)/.055,2.))*smoothstep(.2,.8,r.x);
      float thin=exp(-pow((r.y+.28+.28*r.x)/.035,2.))*smoothstep(.15,.7,r.z);
      return vec3(.14,.145,.155)*(.35*broad+.45*fill)
         +vec3(.38,.39,.41)*(1.0*key+.64*stripe+.42*strip2+.15*thin)
         +vec3(.52,.53,.55)*.62*pow(fill,4.)
         +vec3(.36,.37,.39)*.42*pow(max(0.,dot(r,normalize(vec3(.65,.23,.72)))),4.)
         +vec3(.22,.23,.25)*.28*pow(max(0.,dot(r,normalize(vec3(-.25,-.54,.8)))),7.);
    }
    vec4 glass(vec2 p,float layer,vec3 behind){
      vec2 q=shellUV(p,layer);
      float cov=coverage(q);
      if(cov<-.02)return vec4(0.);
      float e=.008;
      float z=surface(p,layer);
      vec3 n=normalize(vec3(
        (surface(p-vec2(e,0),layer)-surface(p+vec2(e,0),layer))/(2.*e),
        (surface(p-vec2(0,e),layer)-surface(p+vec2(0,e),layer))/(2.*e),1.));
      vec3 v=normalize(vec3(-p.x*.22,.08,1.));
      vec3 refl=reflect(-v,n);
      vec3 refr=refract(-v,n,1./1.48);
      float facing=clamp(dot(n,v),0.,1.);
      float fres=.045+.955*pow(1.-facing,4.);
      float rim=exp(-abs(cov)*18.);
      float body=pow(clamp(.5+.5*refr.x+.25*refr.y,0.,1.),2.);
      float shade=.04+.12*body;
      // Light passing through a dark charcoal frosted sheet.
      vec3 transmitted=vec3(.045,.047,.052)*shade*4.5;
      transmitted+=behind*vec3(.24,.25,.27)*.14;
      vec3 reflected=studio(refl);
      vec3 color=transmitted*(1.-fres)*(.5+.5*facing)+reflected*(.42+.68*fres);
      color+=vec3(.22,.23,.25)*rim*.38;
      color+=vec3(.34,.35,.38)*rim*pow(max(0.,n.y),2.)*.32;
      color*=smoothstep(-.18,.08,p.y);
      return vec4(color, smoothstep(-.018,.025,cov));
    }
    void main(){
      vec2 uv=gl_FragCoord.xy/size;
      float aspect=size.x/size.y;
      vec2 p=vec2((uv.x-.5)*1.82*max(.78,aspect/1.43),uv.y*mix(1.52,.94,smoothstep(.45,1.1,aspect)));
      vec3 col=vec3(.002,.002,.002);
      vec4 rear=glass(p,0.,col);
      col=mix(col,rear.rgb,rear.a);
      vec4 front=glass(p,1.,col);
      col=mix(col,front.rgb,front.a);
      // Fade to black at the screen edges, keeping the site text readable.
      col*=smoothstep(0.,.045,uv.x)*smoothstep(0.,.045,1.-uv.x);
      col*=smoothstep(0.,.09,uv.y);
      col=1.-exp(-col*1.08);
      gl_FragColor=vec4(col,1.);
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
    const ratio=Math.min(devicePixelRatio,1.5,1440/innerWidth,960/innerHeight);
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
