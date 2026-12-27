"""What kind of 3D file an input holds, where the shared cases cannot look. Twin of nanoodle-js tests/mesh-kinds.test.mjs."""

import struct
import tracemalloc
import unittest

from nanoodle.graph import Node
from nanoodle.media import make_data_url
from nanoodle.mesh_file import held_mesh
from nanoodle.requirements import check_step


def data(content):
    return make_data_url(content, "application/octet-stream")


class HeldMeshTest(unittest.TestCase):
    def test_the_kind_of_a_3d_file(self):
        for content, kind in ((b"glTF\x02\0\0\0", "glb"), (b"; FBX 7.7.0", "fbx"), (b"ply\nformat ascii 1.0", "ply"),
                              (b"BLENDER-v300", "blend"), (b"PK\x03\x04....scene.usdc", "usdz"),
                              (b"PK\x03\x04....3D/3dmodel.model", "3mf"), (b"PK\x03\x04....a.txt", "zip"),
                              (b' \n{"asset":{}}', "gltf"), (b"solid part\n", "stl"),
                              (b"# made by hand\n\n#\nv 0 0 0", "obj"), (b"nothing known", "")):
            with self.subTest(content):
                self.assertEqual(held_mesh({"model": data(content)}), kind)
        for fields, kind in (({"model": "data:model/gltf+json,%7B%7D"}, "gltf"),    # not base64: by its type
                             ({"model": "data:application/x-ply;base64,AAAA"}, "ply"),
                             ({"model": "https://cdn.example/a.GLB#top"}, "glb"),
                             # Endings that say nothing.
                             ({"model": "https://cdn.example/a.zip"}, ""), ({"model": "https://cdn.example/a.usd"}, ""),
                             ({"model": "https://cdn.example/a?x=b.stl"}, ""), ({}, ""), ({"model": None, "modelFile": {}}, "")):
            with self.subTest(fields):
                self.assertEqual(held_mesh(fields), kind)

    def test_a_large_file_is_not_decoded_to_tell_its_kind(self):
        triangles = 400_000
        model = data(bytes(80) + struct.pack("<I", triangles) + bytes(50 * triangles))
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        self.assertEqual(held_mesh({"model": model}), "stl")
        self.assertLess(tracemalloc.get_traced_memory()[1], 1e6)

    def test_the_saved_model_of_a_step_without_3d_files_is_not_read_for_them(self):
        node = Node("i", "image", {"model": [], "prompt": "a fox"})
        check_step(node, [], {"model"})


if __name__ == "__main__":
    unittest.main()
