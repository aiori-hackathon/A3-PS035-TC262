import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { RotateCcw } from 'lucide-react';
import { ROUTER_LAYOUT } from '../utils/liveTopologyState';

function getDefaultCameraPos(width, height) {
  const aspect = Math.max(width, 1) / Math.max(height, 1);
  const scale = aspect < 1.35 ? Math.min(1.85, 1.42 / Math.max(aspect, 0.72)) : 1;
  return new THREE.Vector3(0.1 * scale, 4.9 * scale, 5.4 * scale);
}

const DEFAULT_TARGET = new THREE.Vector3(0, 0.1, 0.1);

const STATE_PALETTE = {
  healthy: { top: 0x3d5847, edge: 0x9fd0a9, cable: 0x629c72 },
  broken: { top: 0x774b3d, edge: 0xf0a17b, cable: 0xee795c },
  bgp_amber: { top: 0x5b573b, edge: 0xe7c46b, cable: 0x629c72 },
  unknown: { top: 0x4b4d46, edge: 0x9b9c92, cable: 0x76786f },
};

const PORT_PALETTE = {
  up: 0x84ea9a,
  down: 0xee795c,
  unknown: 0x8d8e84,
};

function createCurvedTube(p1, p2, radius, arcHeight, color, opacity = 1) {
  const mid = new THREE.Vector3().addVectors(p1, p2).multiplyScalar(0.5);
  mid.y += arcHeight;
  const curve = new THREE.QuadraticBezierCurve3(p1, mid, p2);
  const geom = new THREE.TubeGeometry(curve, 24, radius, 8, false);
  const mat = new THREE.MeshStandardMaterial({
    color,
    roughness: 0.45,
    metalness: 0.15,
    transparent: opacity < 1,
    opacity,
  });
  return new THREE.Mesh(geom, mat);
}

function disposeObject(root) {
  root.traverse((obj) => {
    if (obj.geometry) obj.geometry.dispose();
    if (obj.material) {
      if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose());
      else obj.material.dispose();
    }
  });
}

function Fallback2D({ topoState, selection, onSelect, pulseIds }) {
  const links = Object.values(topoState.linkStates);
  const routers = Object.values(topoState.routerStates);
  return (
    <div className="live-2d-fallback" role="region" aria-label="2D topology fallback">
      <svg viewBox="0 0 600 340" className="live-2d-svg" role="img" aria-label="Five-router network topology">
        <polygon points="58,64 318,22 548,118 548,298 118,318 46,248" fill="#282c25" stroke="#4c5246" strokeWidth="1" />
        {links.map((link) => {
          const p1 = ROUTER_LAYOUT[link.a]?.pos2d;
          const p2 = ROUTER_LAYOUT[link.b]?.pos2d;
          if (!p1 || !p2) return null;
          const [x1, y1] = p1;
          const [x2, y2] = p2;
          const mx = (x1 + x2) / 2;
          const my = (y1 + y2) / 2;
          const isSelected = selection === link.id;
          const isPulsing = pulseIds.includes(link.id);
          if (link.state === 'broken') {
            const dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy) || 1;
            const ux = dx / len, uy = dy / len;
            return (
              <g key={link.id} className={`live-2d-link ${isSelected ? 'is-selected' : ''} ${isPulsing ? 'is-pulsing' : ''}`} onClick={() => onSelect(isSelected ? null : link.id)}>
                <line x1={x1} y1={y1} x2={mx - ux * 38} y2={my - uy * 38} stroke="#ee795c" strokeWidth={isSelected ? 6 : 4.5} strokeLinecap="round" />
                <line x1={mx + ux * 38} y1={my + uy * 38} x2={x2} y2={y2} stroke="#ee795c" strokeWidth={isSelected ? 6 : 4.5} strokeLinecap="round" />
                <g transform={`translate(${mx}, ${my})`} className="iso-badge is-down">
                  <rect x="-42" y="-14" width="84" height="28" rx="14" />
                  <text textAnchor="middle" y="4">Link down.</text>
                </g>
              </g>
            );
          }
          const stroke = link.state === 'unknown' ? '#76786f' : '#5f966e';
          return (
            <g key={link.id} className={`live-2d-link ${isSelected ? 'is-selected' : ''} ${isPulsing ? 'is-pulsing' : ''}`} onClick={() => onSelect(isSelected ? null : link.id)}>
              <path d={`M${x1} ${y1} Q${mx} ${my - 22} ${x2} ${y2}`} fill="none" stroke={stroke} strokeWidth={isSelected ? 6 : 4.5} strokeLinecap="round" />
              {link.state !== 'healthy' && (
                <g transform={`translate(${mx}, ${my - 18})`} className={`iso-badge ${link.state === 'bgp_amber' ? 'is-bgp' : 'is-unknown'}`}>
                  <rect x="-62" y="-14" width="124" height="28" rx="14" />
                  <text textAnchor="middle" y="4">{link.label}</text>
                </g>
              )}
            </g>
          );
        })}
        {routers.map((router) => {
          const layout = ROUTER_LAYOUT[router.id];
          if (!layout) return null;
          const [x, y] = layout.pos2d;
          const isSelected = selection === router.id;
          const fill = router.state === 'broken' ? '#6b4b39' : router.state === 'bgp_amber' ? '#5b573b' : router.state === 'unknown' ? '#4b4d46' : '#3d5847';
          const stroke = router.state === 'broken' ? '#f0a17b' : router.state === 'bgp_amber' ? '#e7c46b' : router.state === 'unknown' ? '#9b9c92' : '#9fd0a9';
          return (
            <g key={router.id} transform={`translate(${x}, ${y})`} className={`live-2d-node ${isSelected ? 'is-selected' : ''}`} onClick={() => onSelect(isSelected ? null : router.id)}>
              <polygon points="0,-16 34,0 0,16 -34,0" fill={fill} stroke={isSelected ? '#ffffff' : stroke} strokeWidth={isSelected ? 2.5 : 1.8} />
              <text textAnchor="middle" dominantBaseline="middle" y="1" fill="#fff" fontSize="13" fontWeight="750">{router.id}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function supportsWebGL() {
  try {
    const canvas = document.createElement('canvas');
    return Boolean(window.WebGLRenderingContext && (canvas.getContext('webgl2') || canvas.getContext('webgl')));
  } catch {
    return false;
  }
}

export default function LiveTopology3D({ topoState, selection, onSelect, pulseIds = [] }) {
  const hostRef = useRef(null);
  const controlsRef = useRef(null);
  const cameraRef = useRef(null);
  const sceneGroupRef = useRef(null);
  const onSelectRef = useRef(onSelect);
  const selectionRef = useRef(selection);
  const [webglFailed, setWebglFailed] = useState(() => !supportsWebGL());
  const [labels, setLabels] = useState([]);

  useEffect(() => {
    onSelectRef.current = onSelect;
    selectionRef.current = selection;
  }, [onSelect, selection]);

  // Initialize Three.js renderer, camera, lights, and OrbitControls once.
  useEffect(() => {
    const container = hostRef.current;
    if (!container || webglFailed) return;

    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'default' });
    } catch {
      return;
    }

    const gl = renderer.getContext();
    if (!gl) {
      renderer.dispose();
      return;
    }

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(40, Math.max(container.clientWidth, 1) / Math.max(container.clientHeight, 1), 0.1, 50);
    camera.position.copy(getDefaultCameraPos(container.clientWidth, container.clientHeight));
    cameraRef.current = camera;

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(container.clientWidth, container.clientHeight);
    renderer.domElement.className = 'live-3d-canvas';
    container.appendChild(renderer.domElement);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.enablePan = false;
    controls.minDistance = 4.2;
    controls.maxDistance = 15;
    controls.minPolarAngle = 0.35;
    controls.maxPolarAngle = Math.PI / 2.25;
    controls.target.copy(DEFAULT_TARGET);
    controls.update();
    controlsRef.current = controls;

    scene.add(new THREE.AmbientLight(0xfff7eb, 1.05));
    const dirLight = new THREE.DirectionalLight(0xfff1dc, 1.3);
    dirLight.position.set(4, 8, 5);
    scene.add(dirLight);

    const stage = new THREE.Mesh(
      new THREE.CylinderGeometry(4.4, 4.5, 0.08, 6),
      new THREE.MeshStandardMaterial({ color: 0x282c25, roughness: 0.9, metalness: 0.05 })
    );
    stage.position.set(0, -0.22, 0.1);
    stage.rotation.y = Math.PI / 6;
    scene.add(stage);

    const grid = new THREE.GridHelper(7.5, 10, 0x4c5246, 0x3b4036);
    grid.position.y = -0.17;
    scene.add(grid);

    const dynamicGroup = new THREE.Group();
    scene.add(dynamicGroup);
    sceneGroupRef.current = dynamicGroup;

    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let downPos = null;

    const onPointerDown = (e) => { downPos = { x: e.clientX, y: e.clientY }; };
    const onPointerUp = (e) => {
      if (!downPos) return;
      const moved = Math.hypot(e.clientX - downPos.x, e.clientY - downPos.y);
      downPos = null;
      if (moved > 6) return;
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, camera);
      const hits = raycaster.intersectObjects(dynamicGroup.children, true);
      const hit = hits.find((item) => item.object.userData?.selectId);
      if (hit) {
        const id = hit.object.userData.selectId;
        onSelectRef.current(selectionRef.current === id ? null : id);
      }
    };

    const onContextLost = (e) => {
      e.preventDefault();
      setWebglFailed(true);
    };

    renderer.domElement.addEventListener('pointerdown', onPointerDown);
    renderer.domElement.addEventListener('pointerup', onPointerUp);
    renderer.domElement.addEventListener('webglcontextlost', onContextLost);

    const ro = new ResizeObserver(() => {
      if (!container) return;
      const w = Math.max(container.clientWidth, 1);
      const h = Math.max(container.clientHeight, 1);
      camera.aspect = w / h;
      camera.position.copy(getDefaultCameraPos(w, h));
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    });
    ro.observe(container);

    let rafId = 0;
    const projectLabels = () => {
      const w = container.clientWidth;
      const h = container.clientHeight;
      const next = [];
      for (const child of dynamicGroup.children) {
        if (!child.userData?.labelAnchor) continue;
        const v = child.userData.labelPos.clone().project(camera);
        if (v.z > 1) continue;
        next.push({
          id: child.userData.id,
          kind: child.userData.kind,
          text: child.userData.text,
          tone: child.userData.tone,
          x: (v.x * 0.5 + 0.5) * w,
          y: (-v.y * 0.5 + 0.5) * h,
        });
      }
      setLabels(next);
    };

    let frameCounter = 0;
    const animate = () => {
      rafId = requestAnimationFrame(animate);
      controls.update();
      renderer.render(scene, camera);
      if (frameCounter % 2 === 0) projectLabels();
      frameCounter += 1;
    };
    animate();

    return () => {
      cancelAnimationFrame(rafId);
      ro.disconnect();
      renderer.domElement.removeEventListener('pointerdown', onPointerDown);
      renderer.domElement.removeEventListener('pointerup', onPointerUp);
      renderer.domElement.removeEventListener('webglcontextlost', onContextLost);
      controls.dispose();
      disposeObject(scene);
      renderer.dispose();
      if (renderer.domElement.parentNode === container) {
        container.removeChild(renderer.domElement);
      }
    };
  }, [webglFailed]);

  // Rebuild 3D router & cable meshes when telemetry state or selection changes.
  useEffect(() => {
    const group = sceneGroupRef.current;
    if (!group || !topoState || webglFailed) return;
    while (group.children.length) {
      const child = group.children.pop();
      disposeObject(child);
    }

    // Modeled 3D Routers
    for (const router of Object.values(topoState.routerStates)) {
      const layout = ROUTER_LAYOUT[router.id];
      if (!layout) continue;
      const [x, y, z] = layout.pos3d;
      const palette = STATE_PALETTE[router.state] || STATE_PALETTE.unknown;
      const isSelected = selection === router.id;
      const isPulsing = pulseIds.includes(router.id);

      const routerGroup = new THREE.Group();
      routerGroup.position.set(x, y, z);

      // Chassis body
      const body = new THREE.Mesh(
        new THREE.BoxGeometry(0.92, 0.34, 0.72),
        new THREE.MeshStandardMaterial({ color: palette.top, roughness: 0.48, metalness: 0.2 })
      );
      body.position.y = 0.05;
      body.userData = { selectId: router.id };
      routerGroup.add(body);

      // Top highlight plate
      const plate = new THREE.Mesh(
        new THREE.BoxGeometry(0.84, 0.05, 0.64),
        new THREE.MeshStandardMaterial({
          color: isSelected ? 0xffffff : palette.edge,
          emissive: isPulsing ? palette.edge : 0x000000,
          emissiveIntensity: isPulsing ? 0.45 : 0,
          roughness: 0.35,
        })
      );
      plate.position.y = 0.24;
      plate.userData = { selectId: router.id };
      routerGroup.add(plate);

      // Visible front port LEDs
      router.ports.forEach((port, idx) => {
        const led = new THREE.Mesh(
          new THREE.SphereGeometry(0.055, 10, 10),
          new THREE.MeshBasicMaterial({ color: PORT_PALETTE[port.tone] || PORT_PALETTE.unknown })
        );
        led.position.set(-0.24 + idx * 0.22, 0.06, 0.37);
        led.userData = { selectId: router.id };
        routerGroup.add(led);
      });

      routerGroup.userData = {
        labelAnchor: true,
        id: router.id,
        kind: 'router',
        text: router.id,
        tone: router.state,
        labelPos: new THREE.Vector3(x, y + 0.55, z),
      };
      group.add(routerGroup);
    }

    // Curved 3D Cables
    for (const link of Object.values(topoState.linkStates)) {
      const aLayout = ROUTER_LAYOUT[link.a];
      const bLayout = ROUTER_LAYOUT[link.b];
      if (!aLayout || !bLayout) continue;
      const p1 = new THREE.Vector3(...aLayout.pos3d).add(new THREE.Vector3(0, 0.06, 0));
      const p2 = new THREE.Vector3(...bLayout.pos3d).add(new THREE.Vector3(0, 0.06, 0));
      const isSelected = selection === link.id;
      const palette = STATE_PALETTE[link.state] || STATE_PALETTE.unknown;
      const radius = isSelected ? 0.065 : 0.045;

      const linkGroup = new THREE.Group();
      if (link.state === 'broken') {
        const mid = new THREE.Vector3().addVectors(p1, p2).multiplyScalar(0.5);
        const dir = new THREE.Vector3().subVectors(p2, p1).normalize();
        const end1 = mid.clone().addScaledVector(dir, -0.45);
        const end2 = mid.clone().addScaledVector(dir, 0.45);
        const seg1 = createCurvedTube(p1, end1, radius, 0.14, palette.cable);
        const seg2 = createCurvedTube(end2, p2, radius, 0.14, palette.cable);
        seg1.userData = { selectId: link.id };
        seg2.userData = { selectId: link.id };
        linkGroup.add(seg1, seg2);

        const capMat = new THREE.MeshBasicMaterial({ color: 0xffd0b4 });
        const cap1 = new THREE.Mesh(new THREE.SphereGeometry(0.08, 10, 10), capMat);
        cap1.position.copy(end1);
        const cap2 = new THREE.Mesh(new THREE.SphereGeometry(0.08, 10, 10), capMat);
        cap2.position.copy(end2);
        linkGroup.add(cap1, cap2);

        linkGroup.userData = {
          labelAnchor: true,
          id: link.id,
          kind: 'badge',
          text: 'Link down.',
          tone: 'broken',
          labelPos: mid.clone().add(new THREE.Vector3(0, 0.35, 0)),
        };
      } else {
        const tube = createCurvedTube(p1, p2, radius, 0.25, palette.cable);
        tube.userData = { selectId: link.id };
        linkGroup.add(tube);

        if (link.state === 'bgp_amber' || link.state === 'unknown') {
          const mid = new THREE.Vector3().addVectors(p1, p2).multiplyScalar(0.5).add(new THREE.Vector3(0, 0.45, 0));
          linkGroup.userData = {
            labelAnchor: true,
            id: link.id,
            kind: 'badge',
            text: link.label,
            tone: link.state,
            labelPos: mid,
          };
        }
      }
      group.add(linkGroup);
    }
  }, [topoState, selection, pulseIds, webglFailed]);

  function resetView() {
    const container = hostRef.current;
    if (!cameraRef.current || !controlsRef.current || !container) return;
    cameraRef.current.position.copy(getDefaultCameraPos(container.clientWidth, container.clientHeight));
    controlsRef.current.target.copy(DEFAULT_TARGET);
    controlsRef.current.update();
  }

  if (!topoState) return null;

  return (
    <div className="live-3d-shell" aria-label="Interactive 3D network topology">
      <div className="live-3d-toolbar">
        <span className={`live-fresh-chip ${topoState.isStale ? 'is-stale' : 'is-fresh'}`}>
          {topoState.isStale ? `Stale · ${topoState.observedAt ? new Date(topoState.observedAt).toLocaleTimeString() : 'Unknown time'}` : 'Recent snapshot'}
        </span>
        {!webglFailed && (
          <button type="button" className="live-3d-reset" onClick={resetView}>
            <RotateCcw size={13} /> Reset view
          </button>
        )}
      </div>

      {webglFailed ? (
        <Fallback2D topoState={topoState} selection={selection} onSelect={onSelect} pulseIds={pulseIds} />
      ) : (
        <div ref={hostRef} className="live-3d-canvas-host">
          <div className="live-3d-overlay" aria-hidden="false">
            {labels.map((item) => (
              <button
                key={`${item.kind}-${item.id}`}
                type="button"
                className={`live-3d-label kind-${item.kind} tone-${item.tone} ${selection === item.id ? 'is-selected' : ''} ${pulseIds.includes(item.id) ? 'is-pulsing' : ''}`}
                style={{ left: `${item.x}px`, top: `${item.y}px` }}
                aria-pressed={selection === item.id}
                onClick={() => onSelect(selection === item.id ? null : item.id)}
              >
                {item.text}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Accessible quick-select buttons for keyboard & screen-reader users */}
      <div className="live-3d-link-strip" role="group" aria-label="Select router or link">
        {Object.values(topoState.linkStates).map((link) => (
          <button
            key={link.id}
            type="button"
            className={`live-3d-chip tone-${link.state} ${selection === link.id ? 'is-selected' : ''}`}
            aria-pressed={selection === link.id}
            onClick={() => onSelect(selection === link.id ? null : link.id)}
          >
            <i /> {link.id} · {link.label}
          </button>
        ))}
      </div>
    </div>
  );
}
