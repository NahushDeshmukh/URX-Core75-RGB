"""LayerLight application wiring (hardware-free). Joins the independent layers (models, storage, devices) without coupling them."""
from .storage_setup import default_scene_storage

__all__ = ["default_scene_storage"]
