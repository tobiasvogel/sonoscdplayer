import * as THREE from 'three'
import {
    OrbitControls
} from 'three/addons/controls/OrbitControls.js'
import {
    GLTFLoader
} from 'three/addons/loaders/GLTFLoader.js'
import {
    MeshoptDecoder
} from 'three/addons/libs/meshopt_decoder.module.js'
import GUI from 'lil-gui';

function createPLAMaterial(options = {}) {
  const {
    color = 0x3b82f6,
    layerHeight = 0.02,
    layerStrength = 0.35,
    roughness = 0.48,
    clearcoat = 0.15,
  } = options;

  const material = new THREE.MeshPhysicalMaterial({
    color,
    roughness,
    metalness: 0.0,
    clearcoat,
    clearcoatRoughness: 0.4,
  });

  material.onBeforeCompile = (shader) => {
    shader.uniforms.uLayerHeight = { value: layerHeight };
    shader.uniforms.uLayerStrength = { value: layerStrength };

    shader.vertexShader = shader.vertexShader
      .replace(
        '#include <common>',
        `#include <common>
         varying vec3 vWorldPos;`
      )
      .replace(
        '#include <project_vertex>',
        `#include <project_vertex>
         vWorldPos = (modelMatrix * vec4(transformed, 1.0)).xyz;`
      );

    shader.fragmentShader = shader.fragmentShader
      .replace(
        '#include <common>',
        `#include <common>
         varying vec3 vWorldPos;
         uniform float uLayerHeight;
         uniform float uLayerStrength;

         // Computes a 0.0 -> 1.0 anti-aliasing factor based on pixel footprint
         float getLayerAA(float coord, float stepSize) {
           float cyclesPerPixel = fwidth(coord) / stepSize;
           // Fade out smoothly as layers approach the Nyquist limit (0.5 cycles/pixel)
           return 1.0 - smoothstep(0.18, 0.55, cyclesPerPixel);
         }`
      )
      .replace(
        '#include <roughnessmap_fragment>',
        `#include <roughnessmap_fragment>
         float aaRough = getLayerAA(vWorldPos.y, uLayerHeight);
         float layerPhase = fract(vWorldPos.y / uLayerHeight);
         float beadProfile = sin(layerPhase * 3.14159265);
         
         // Blend towards average roughness (0.5 profile) when zoomed out
         float filteredCrevice = mix(0.5, 1.0 - beadProfile, aaRough);
         roughnessFactor = clamp(roughnessFactor + filteredCrevice * 0.18, 0.05, 1.0);`
      )
      .replace(
        '#include <normal_fragment_maps>',
        `#include <normal_fragment_maps>
         float aaNorm = getLayerAA(vWorldPos.y, uLayerHeight);
         float phase = fract(vWorldPos.y / uLayerHeight);
         
         // Attenuate ridge slope to 0 when layers are too small to resolve cleanly
         float ridgeSlope = cos(phase * 3.14159265) * uLayerStrength * aaNorm;
         
         vec3 viewUp = normalize(mat3(viewMatrix) * vec3(0.0, 1.0, 0.0));
         normal = normalize(normal + viewUp * ridgeSlope);`
      );
  };

  material.customProgramCacheKey = () => 'pla-3d-printed-material-aa';

  return material;
}

const edgeMaterial = new THREE.LineBasicMaterial({ color: 0x606060 });

const canvas = document.querySelector('#canvas')
const renderer = new THREE.WebGLRenderer({
    canvas,
    antialias: true
})
renderer.setSize(window.innerWidth, window.innerHeight)
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))

const scene = new THREE.Scene()
const camera = new THREE.PerspectiveCamera(75, window.innerWidth / window.innerHeight, 0.01, 5000);
camera.position.z = 0.25;
camera.position.x = 0.25;
camera.position.y = 0.125;

const controls = new OrbitControls(camera, canvas)
controls.enableDamping = true

const models = new Map([
    ['PRINTED===Base', '/models/Base.glb '],
    ['PRINTED===Ceiling Bracket', '/models/Ceiling-Bracket.glb'],
    ['PRINTED===Back Panel', '/models/Back-Panel.glb'],
    ['PRINTED===Case Cover', '/models/Case-Cover.glb'],
    ['PRINTED===Display Bracket', '/models/Display-Bracket.glb'],
    ['PRINTED===Encoder Knob', '/models/Encoder-Knob.glb'],
    ['PRINTED===Filter Mesh (Right)', '/models/Filter-Mesh-2.glb'],
    ['PRINTED===Filter Mesh (Left)', '/models/Filter-Mesh.glb'],
    ['PRINTED===Front Panel', '/models/Front-Panel.glb'],
    ['PRINTED===Drive Crossbeam (Front)', '/models/Optical-Drive-Crossbeam.glb'],
    ['PRINTED===Drive Crossbeam (Back)', '/models/Optical-Drive-Crossbeam_2.glb'],
    ['PRINTED===Drive Support (Left)', '/models/Optical-Drive-Support_Left.glb'],
    ['PRINTED===Drive Support (Right)', '/models/Optical-Drive-Support_Right.glb'],
    ['PRINTED===Raspberry Pi Mounting Bracket', '/models/Raspberry-Pi_Mounting-Bracket.glb'],
    ['PRINTED===Side Panel (Left)', '/models/Side-Panel_Left.glb'],
    ['PRINTED===Side Panel (Right)', '/models/Side-Panel_Right.glb'],
    ['PRINTED===(Slim) Optical Drive Bracket', '/models/Slim-Optical-Drive-Bracket.glb'],
    ['PRINTED===Controller Board Bracket', '/models/Button-Controller-Bracket.glb'],
    ['PRINTED===Push Buttons', '/models/Push-Buttons.glb'],
    ['ELECTRONICS===Controller Board', '/models/Controller-Board.glb'],
    ['ELECTRONICS===USB-Hub', '/models/USB-Hub.glb'],
    ['ELECTRONICS===Raspberry Pi 4', '/models/Raspberry_Pi.glb'],
    ['SHEETMETAL===Sheet Metal Case', '/models/SheetMetal-Case.glb']
]);

function trimFileName(fileName) {
    if ((fileName.match(/===/g) || []).length !== 1) {
        return;
    }
    return fileName.split("===")[1];
}

function trimCategory(fileName) {
    if ((fileName.match(/===/g) || []).length !== 1) {
        return;
    }
    return fileName.split("===")[0];
}

const sceneAssetList = [];

const fileIterator = models[Symbol.iterator]();

const loader = new GLTFLoader().setMeshoptDecoder(MeshoptDecoder);

const gui = new GUI();
const folderPrinted = gui.addFolder('3D-Printed Parts');
const folderElectronics = gui.addFolder('Electronic Components');
const folderCables = gui.addFolder('Cabling / Wiring ');
const folderHardware = gui.addFolder('Hardware');
const sheetMetal = gui.addFolder('Optional Sheet Metal Case');

for (const fileToLoad of fileIterator) {
    loader.load(fileToLoad[1], (gltf) => {

        const objectName = trimFileName(fileToLoad[0]);
        const object = {
            [objectName]: true
        };
        const category = trimCategory(fileToLoad[0]);

        const model = gltf.scene;

        if (category === "PRINTED") {

            const layerHeight = 0.0002

            const plaMaterial = createPLAMaterial({
                color: 0xbababa,
                layerHeight: layerHeight,
                layerStrength: 0.45,
                roughness: 0.48,
            });

            // 3. Traverse the loaded scene and apply to all meshes
            model.traverse((child) => {
                if (child.isMesh) {

                    child.material = plaMaterial;
                    child.castShadow = true;
                    child.receiveShadow = true;

                    child.material.polygonOffset = true;
                    child.material.polygonOffsetFactor = 1;
                    child.material.polygonOffsetUnits = 1;

                    const edges = new THREE.EdgesGeometry(child.geometry, 35);
                    const line = new THREE.LineSegments(edges, edgeMaterial);
                    child.add(line);
                }
            });

        }

        scene.add(model);

        let uuid = scene.children[(scene.children.length - 1)].uuid;

        sceneAssetList.push(new Array(fileToLoad[1], objectName, category, uuid));

        if (category === "PRINTED") {
            folderPrinted.add(object, trimFileName(fileToLoad[0])).onChange(value => {
                toggleModel(uuid, value);
            });
        } else if (category === "ELECTRONICS") {
            folderElectronics.add(object, trimFileName(fileToLoad[0])).onChange(value => {
                toggleModel(uuid, value);
            });
        } else if (category === "CABLES") {
            folderCables.add(object, trimFileName(fileToLoad[0])).onChange(value => {
                toggleModel(uuid, value);
            });
        } else if (category === "HARDWARE") {
            folderHardware.add(object, trimFileName(fileToLoad[0])).onChange(value => {
                toggleModel(uuid, value);
            });
        } else if (category === "SHEETMETAL") {
            sheetMetal.add(object, trimFileName(fileToLoad[0])).onChange(value => {
                toggleModel(uuid, value);
            });
        } else {
            console.log(category);
        }
    });
}

scene.add(new THREE.AmbientLight('white', 0.5))
const sun = new THREE.DirectionalLight('white', 2)
sun.position.set(3, 3, 3)
scene.add(sun)

function toggleModel(uuid, state) {
    scene.children.forEach(function(asset) {
        if (uuid === asset.uuid) {
            asset.visible = state;
        }
    });
}

window.addEventListener('resize', () => {
    camera.aspect = window.innerWidth / window.innerHeight
    camera.updateProjectionMatrix()
    renderer.setSize(window.innerWidth, window.innerHeight)
})

const tick = () => {
    controls.update()
    renderer.render(scene, camera)
    requestAnimationFrame(tick)
}
tick()