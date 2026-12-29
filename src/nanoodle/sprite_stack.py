"""Local sprite slicing, orthographic projection and turntable rendering."""
import math
from itertools import chain

from .errors import NanoodleError
from .fields import is_true, json_text, number_within, round_half_up
from .media import make_data_url, media_bytes
from .mesh_file import open_mesh


def view_settings(fields):
    """(pitch, scale, layer spacing) of a view, checked."""
    return (number_within(fields, "pitch", 30, 0, 90), number_within(fields, "scale", 3, 1, 8),
            number_within(fields, "spacing", 1, 0, 4))


def turntable_settings(fields):
    """(picture count, duration, first yaw, last yaw) of a turntable video, checked."""
    fps = number_within(fields, "fps", 24, 1, 60, integer=True)
    duration = number_within(fields, "duration", 3, 0.25, 30)
    return (max(2, round_half_up(fps * duration)), duration, _yaw(fields, "yawStart", 0), _yaw(fields, "yawEnd", 360))


def _yaw(fields, key, default):
    return number_within(fields, key, default, -3600, 3600)


def check_render_settings(fields):
    view_settings(fields)
    _yaw(fields, "yaw", 35)
    if is_true(fields.get("turntable")):
        turntable_settings(fields)


class _Projection:
    """Precompute sheet occupancy and view dimensions once for all angles."""

    def __init__(self, sheet, fields):
        width, tile, data = sheet
        if not 16 <= tile <= 128 or width % tile or not 8 <= width // tile <= 128:
            raise NanoodleError("Expected a horizontal Slice 3D sheet with 8–128 square tiles of 16–128 pixels.")
        if len(data) != width * tile * 4:
            raise NanoodleError("Invalid sprite sheet dimensions.")
        self.tile = tile
        self.sheet_width = width
        self.data = data
        self.pixels = memoryview(data).cast("I")
        self.layers = width // tile
        pitch, self.scale, spacing = view_settings(fields)
        pitch *= math.pi / 180
        spacing *= (tile - 2) / self.layers
        self.rise = spacing * math.cos(pitch)
        self.squash = max(1 / tile, math.sin(pitch))
        diagonal = tile * math.sqrt(2)
        self.width = 2 * math.ceil((diagonal * self.scale + 4) / 2)
        self.height = 2 * math.ceil(((diagonal * self.squash + self.rise * (self.layers - 1)) * self.scale + 4) / 2)
        # Exclude transparent layers and margins before projecting the pixels.
        alpha = data[3::4]
        self.bounds = []
        for layer in range(self.layers):
            left, top, right, bottom = tile, tile, 0, 0
            for y in range(tile):
                start = y * width + layer * tile
                row = alpha[start:start + tile]
                end = len(row.rstrip(b"\0"))
                if end:
                    left = min(left, tile - len(row.lstrip(b"\0")))
                    right = max(right, end)
                    top, bottom = min(top, y), y + 1
            if right:
                self.bounds.append((layer, left, top, right, bottom))

    def frame(self, yaw, check_cancel):
        width, height, scale = self.width, self.height, self.scale
        data = bytearray(width * height * 4)
        dest = memoryview(data).cast("I")
        angle = yaw * math.pi / 180
        c, s = math.cos(angle), math.sin(angle)
        tile, half = self.tile, self.tile / 2
        dx = [(x + 0.5 - width / 2) / scale for x in range(width)]
        cdx = [c * x for x in dx]
        sdx = [-s * x for x in dx]
        floor = math.floor
        source = self.data
        for layer, x0, y0, x1, y1 in self.bounds:
            check_cancel()
            cy = height / 2 + ((self.layers - 1) / 2 - layer) * self.rise * scale
            corners = [(u - half, v - half) for u in (x0, x1) for v in (y0, y1)]
            px = [(c * u - s * v) * scale + width / 2 for u, v in corners]
            py = [(s * u + c * v) * scale * self.squash + cy for u, v in corners]
            left, right = max(0, floor(min(px))), min(width, math.ceil(max(px)))
            top, bottom = max(0, floor(min(py))), min(height, math.ceil(max(py)))
            for y in range(top, bottom):
                if (y - top) % 32 == 0:
                    check_cancel()
                dy = (y + 0.5 - cy) / (scale * self.squash)
                sy, cy_rot = s * dy, c * dy
                row = y * width
                for x in range(left, right):
                    # Preserve JS's operation order at integer texel boundaries.
                    u = floor(cdx[x] + sy + half)
                    v = floor(sdx[x] + cy_rot + half)
                    if not (x0 <= u < x1 and y0 <= v < y1):
                        continue
                    src = v * self.sheet_width + layer * tile + u
                    src_byte = src * 4
                    alpha = source[src_byte + 3]
                    if not alpha:
                        continue
                    dst = row + x
                    dst_byte = dst * 4
                    if alpha == 255 or not data[dst_byte + 3]:
                        dest[dst] = self.pixels[src]
                    else:
                        # Straight-alpha source-over with ties-to-even byte clamping.
                        under = data[dst_byte + 3] * (1 - alpha / 255)
                        total = alpha + under
                        for k in range(3):
                            data[dst_byte + k] = round((source[src_byte + k] * alpha + data[dst_byte + k] * under) / total)
                        data[dst_byte + 3] = round(total)
        return data


def run_sprite(engine, node, inp, on_cost):
    from .sprite_codecs import decode_image, encode_png

    check_cancel = engine.check_cancel
    check_cancel()
    source_port = "model" if node.type == "slice-3d" else "sheet"
    if not inp.get(source_port):
        raise NanoodleError(f"Wire {source_port} into {node.type}.", code="missing-input")
    fetch = engine.local_fetcher()
    fields = node.fields
    out = {}

    def media(data, mime):
        return engine._media_ref(make_data_url(data, mime), mime)

    animation = None
    if node.type == "slice-3d":
        from .sprite_animation import encode_stack_animation
        from .sprite_geometry import slice_sequence, slice_settings

        palette = None
        if slice_settings(fields)[2] and inp.get("paletteImage"):
            palette = decode_image(media_bytes(inp["paletteImage"], fetch))
        width, height, atlases, layout = open_mesh(
            inp["model"], ("glb", "gltf", "ply"), lambda source: media_bytes(source, engine.model_fetcher()),
            lambda raw: slice_sequence(raw, fields, palette, decode_image, check_cancel=check_cancel))
        first = next(atlases)
        motion = layout.get("animation")
        if motion:
            data = encode_stack_animation(width, height, chain((first,), atlases), motion["frames"],
                                          motion["duration"], loop=motion.get("loop", True))
        else:
            data = encode_png(width, height, first)
        out["sheet"] = media(data, "image/png")
        out["layout"] = json_text(layout)
        view = _Projection((width, height, first), {})
        yaw = 35
    else:
        from .sprite_animation import read_stack_animation

        raw = media_bytes(inp["sheet"], fetch)
        animation = read_stack_animation(raw)
        view = _Projection(animation.sheet(0) if animation else decode_image(raw), fields)
        yaw = _yaw(fields, "yaw", 35)
    frame = view.frame(yaw, check_cancel)
    out["image"] = media(encode_png(view.width, view.height, frame), "image/png")

    turntable = is_true(fields.get("turntable"))
    if node.type == "sprite-stack-render" and (animation or turntable):
        from .sprite_video import encode_mp4

        if turntable:
            count, duration, start, end = turntable_settings(fields)
        else:
            count = len(animation.data)
            duration = count * animation.delays[0]

        def frames():
            current_index, current_view = 0, view
            for i in range(count):
                check_cancel()
                angle = start + (end - start) * i / (count - 1) if turntable else yaw
                if animation:
                    index = i
                    if turntable:
                        elapsed = i * duration / count
                        poses = len(animation.data)
                        index = math.floor(elapsed * poses / (animation.delays[0] * poses))
                        index = index % poses if animation.loop else min(index, poses - 1)
                    if index != current_index:
                        current_view = view if index == 0 else _Projection(animation.sheet(index), fields)
                        current_index = index
                yield frame if current_index == 0 and angle == yaw else current_view.frame(angle, check_cancel)

        out["video"] = media(encode_mp4(view.width, view.height, frames(), duration), "video/mp4")
    check_cancel()
    return out
