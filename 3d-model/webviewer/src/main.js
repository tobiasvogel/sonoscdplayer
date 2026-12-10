import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js'
import GUI from 'lil-gui';


const canvas = document.querySelector('#canvas')
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true })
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
  ['ELECTRONICS===Controller Board', '/models/Controller-Board.glb'],
  ['ELECTRONICS===USB-Hub', '/models/USB-Hub.glb'],
  ['ELECTRONICS===Raspberry Pi 4', '/models/Raspberry_Pi.glb']
]);

function trimFileName(fileName) {
    if((fileName.match(/===/g) || []).length !== 1) { return; }
    return fileName.split("===")[1];
}

function trimCategory(fileName) {
    if((fileName.match(/===/g) || []).length !== 1) { return; }
    return fileName.split("===")[0];
}

const sceneAssetList = [];

const fileIterator = models[Symbol.iterator]();

const loader = new GLTFLoader().setMeshoptDecoder(MeshoptDecoder);

const gui = new GUI();
const folderPrinted = gui.addFolder( '3D-Printed Parts' );
const folderElectronics = gui.addFolder ( 'Electronic Components' );
const folderCables = gui.addFolder( 'Cabling / Wiring ' );
const folderHardware = gui.addFolder( 'Hardware' );

for (const fileToLoad of fileIterator) {
  loader.load(fileToLoad[1], (gltf) => {
    scene.add(gltf.scene)
    let uuid = scene.children[(scene.children.length - 1)].uuid;

    const objectName = trimFileName(fileToLoad[0]);
    const object = { [objectName]: true };
    const category = trimCategory(fileToLoad[0]);
    sceneAssetList.push(new Array(fileToLoad[1], objectName, category, uuid));

    if (category==="PRINTED") {
      folderPrinted.add( object, trimFileName(fileToLoad[0])).onChange(value => { toggleModel(uuid, value); } );
    } else if (category==="ELECTRONICS") {
      folderElectronics.add( object, trimFileName(fileToLoad[0])).onChange(value => { toggleModel(uuid, value); } );
    } else if (category==="CABLES") {
      folderCables.add( object, trimFileName(fileToLoad[0])).onChange(value => { toggleModel(uuid, value); });
    } else if (category==="HARDWARE") {
      folderHardware.add( object, trimFileName(fileToLoad[0])).onChange(value => { toggleModel(uuid, value); });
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
  scene.children.forEach(function (asset) {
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