
# -*- coding: utf-8 -*-
"""Patch live3d_viewer.html:
   1. Remove headlight beam cones from AUVs
   2. Add Comms toggle button (OFF by default, shows links when ON)
   3. Fix Chase AMV0 camera (disable OrbitControls, smooth follow)
"""

HTML = r'c:/Users/sneha/fault-tolerant-multi-auv/live3d_viewer.html'
with open(HTML, 'r', encoding='utf-8') as f:
    h = f.read()

ok = 0; fail = 0

def sub(old, new, label=''):
    global h, ok, fail
    if old in h:
        h = h.replace(old, new, 1)
        ok += 1
    else:
        print(f'  MISS [{label}]: {old[:55].strip()}')
        fail += 1

# ─── 1. Remove the headlight beam cone ────────────────────────────────────────
sub(
    '  // Beam cone\n'
    '  const beam=new T.Mesh(new T.ConeGeometry(24,120,20,1,true),\n'
    '    new T.MeshBasicMaterial({color:0xc8f8ff,transparent:true,opacity:0.12,blending:T.AdditiveBlending,side:T.DoubleSide,depthWrite:false}));\n'
    '  beam.rotation.z=-Math.PI/2; beam.position.x=100; g.add(beam);',
    '  // (beam cone removed)',
    'remove-beam-cone'
)

# ─── 2. Add "Comms" toggle button to the top bar HTML ─────────────────────────
sub(
    '    <button class="tb-btn" id="btnBright">Bright</button>',
    '    <button class="tb-btn" id="btnComms">Comms</button>\n'
    '    <button class="tb-btn" id="btnBright">Bright</button>',
    'comms-btn-html'
)

# ─── 3. Wire up Comms button JS (after the Bright button handler) ──────────────
sub(
    'let bright=false;\ndocument.getElementById(\'btnBright\').addEventListener(\'click\',()=>{',
    'let showComms=false;\n'
    'document.getElementById(\'btnComms\').addEventListener(\'click\',()=>{\n'
    '  showComms=!showComms;\n'
    '  document.getElementById(\'btnComms\').classList.toggle(\'on\',showComms);\n'
    '  // hide/show existing comm objects\n'
    '  Object.values(COs).forEach(o=>{ o.line.visible=showComms&&o.line.userData.active; o.dot.visible=showComms&&o.dot.userData.active; });\n'
    '});\n'
    'let bright=false;\ndocument.getElementById(\'btnBright\').addEventListener(\'click\',()=>{',
    'comms-btn-js'
)

# ─── 4. Gate comm link visibility behind showComms flag ───────────────────────
# In upComm, mark objects as active and only make visible if showComms
sub(
    '  o.line.visible=true; o.dot.visible=true;',
    '  o.line.userData.active=true; o.dot.userData.active=true;\n'
    '  o.line.visible=showComms; o.dot.visible=showComms;',
    'comm-visibility-gate'
)

# When comms go inactive, also mark them
sub(
    "  Object.entries(COs).forEach(([k,o])=>{if(!actC.has(k)){o.line.visible=false;o.dot.visible=false;}});",
    "  Object.entries(COs).forEach(([k,o])=>{"
    "if(!actC.has(k)){o.line.userData.active=false;o.dot.userData.active=false;o.line.visible=false;o.dot.visible=false;}});",
    'comm-inactive-gate'
)

# ─── 5. Fix Chase AMV0 camera ─────────────────────────────────────────────────
# Replace old (broken) chase cam setup — it relied on orbit controls still running
sub(
    "document.getElementById('btnOrb').addEventListener('click',()=>{ camMode='orbit'; ctrl.autoRotate=true; setBtn('btnOrb'); });\n"
    "document.getElementById('btnTop').addEventListener('click',()=>{ camMode='top'; ctrl.autoRotate=false; cam.position.set(500,1200,500); ctrl.target.set(500,-70,500); setBtn('btnTop'); });\n"
    "document.getElementById('btnChase').addEventListener('click',()=>{ camMode='chase'; ctrl.autoRotate=false; setBtn('btnChase'); });",
    "document.getElementById('btnOrb').addEventListener('click',()=>{\n"
    "  camMode='orbit'; ctrl.autoRotate=true; ctrl.enabled=true; setBtn('btnOrb');\n"
    "});\n"
    "document.getElementById('btnTop').addEventListener('click',()=>{\n"
    "  camMode='top'; ctrl.autoRotate=false; ctrl.enabled=true;\n"
    "  cam.position.set(500,1200,500); ctrl.target.set(500,-70,500); setBtn('btnTop');\n"
    "});\n"
    "document.getElementById('btnChase').addEventListener('click',()=>{\n"
    "  camMode='chase'; ctrl.autoRotate=false; ctrl.enabled=false; setBtn('btnChase');\n"
    "});",
    'chase-setup'
)

# Replace old chase camera per-frame block (was inside applyState, unreliable)
sub(
    '    // Chase cam\n'
    '    if(camMode===\'chase\'&&a.amv_id===0){\n'
    '      const behind=new T.Vector3(-80,28,0).applyAxisAngle(new T.Vector3(0,1,0),-(a.heading_rad||0));\n'
    '      cam.position.lerp(g.position.clone().add(behind),0.08);\n'
    '      ctrl.target.lerp(g.position,0.08);\n'
    '    }',
    '    // (chase cam handled in animate loop)',
    'chase-in-applystate'
)

# Add proper chase cam in the animate loop (smooth, controls-independent)
sub(
    "  if(camMode!=='chase') ctrl.update();\n  comp.render();",
    "  if(camMode==='chase'){\n"
    "    // Find AMV0 group and smoothly follow\n"
    "    const chaseG=AMs[0];\n"
    "    if(chaseG){\n"
    "      const hr=latestState?((latestState.amvs.find(a=>a.amv_id===0)||{}).heading_rad||0):0;\n"
    "      // Camera sits 100m behind + 45m above\n"
    "      const offset=new T.Vector3(-100,45,0).applyAxisAngle(new T.Vector3(0,1,0),-hr);\n"
    "      const targetPos=chaseG.position.clone().add(offset);\n"
    "      cam.position.lerp(targetPos,0.06);\n"
    "      const lookAt=chaseG.position.clone().add(new T.Vector3(0,5,0));\n"
    "      // Manually aim camera\n"
    "      cam.lookAt(lookAt);\n"
    "    }\n"
    "  } else {\n"
    "    ctrl.update();\n"
    "  }\n"
    "  comp.render();",
    'chase-animate-loop'
)

# Also re-enable controls when switching away from chase
sub(
    "function setBtn(id){['btnOrb','btnTop','btnChase'].forEach(b=>document.getElementById(b).classList.toggle('on',b===id));}",
    "function setBtn(id){['btnOrb','btnTop','btnChase'].forEach(b=>document.getElementById(b).classList.toggle('on',b===id));}\n"
    "// If switching away from chase, re-enable controls (already handled per-button but safety net)\n",
    'setBtn-note'
)

print(f'\nResult: {ok} ok, {fail} failed')
with open(HTML, 'w', encoding='utf-8') as f:
    f.write(h)
print('Written.')

