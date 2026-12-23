from worlds.LauncherComponents import Component, components, Type, launch_subprocess, icon_paths
from settings import Group, Bool, UserFolderPath, _world_settings_name_cache
from typing import Any, ClassVar, Literal, NamedTuple, Callable,Optional
from worlds.AutoWorld import World
from BaseClasses import CollectionState,Entrance
from collections import Counter
from enum import Enum

def launch_client(*args):
    from Utils import messagebox, version_tuple
    if version_tuple < (0, 6, 2):
        from CommonClient import gui_enabled
        if gui_enabled:
            messagebox("Failure", "Running incompatible version of AP; either downgrade UT or upgrade AP", True)
        else:
            print("Running incompatible version of AP; either downgrade UT or upgrade AP")
        return

    from worlds.LauncherComponents import launch
    from .TrackerClient import launch as TCMain
    launch(TCMain, name="Universal Tracker client", args=args)

from Utils import tuplize_version

# NO UNDERSCORES YOU IDIOT
UT_VERSION = "v0.3.10"

UT_VERSION_TUPLE = tuplize_version(UT_VERSION[1:].split("-",1)[0])

class CurrentTrackerState(NamedTuple):
    all_items: Counter
    prog_items: Counter
    glitched_locations: list[str]
    events: list[str]
    event_locations: list[str]
    in_logic_locations: list[str]
    in_logic_regions: list[str]
    unconnected_entrances: list[Entrance]
    readable_locations: list[str]
    hinted_locations: list
    state: Optional[CollectionState]
    glitches_state: Optional[CollectionState]

    @staticmethod
    def init_empty_state() -> "CurrentTrackerState":
        return CurrentTrackerState(Counter(),Counter(),[],[],[],[],[],[],[],[],None,None)

class DeferredEntranceMode(Enum):
    """Determines how worlds should be allowed to use deferred entrances
    on: Force worlds to disconnect entrances
    default: Allow worlds to decide if entrances should be deferred
    off: Force worlds to connect all entrances
    """

    forced = "on"
    default = "default"
    disabled = "off"

class TrackerException(Exception):

    def __init__(self, *args: object, message:str) -> None:
        self.message = message
        super().__init__(*args)

class HostImportException(Exception):
    pass
class TrackerSettings(Group):
    class TrackerPlayersPath(UserFolderPath):
        """Players folder for UT look for YAMLs"""

    class RegionNameBool(Bool):
        """Show Region names in the UT tab"""

    class LocationNameBool(Bool):
        """Show Location names in the UT tab"""

    class HideExcluded(Bool):
        """Have the UT tab ignore excluded locations"""
    
    class UseSplitMapIcons(Bool):
        """Use split icons rather then mixed for the UT map tab"""
    
    class DisplayGlitchedLogic(Bool):
        """Enable showing Glitched/yellow logic in tracker tab"""
    
    class SettingDeferredEntranceMode(str):
        """Determines how worlds should be allowed to use deferred entrances
        on: Force worlds to disconnect entrances
        default: Allow worlds to decide if entrances should be deferred
        off: Force worlds to connect all entrances
        """

    class SaveEnteredCommands(Bool):
        """Enable saving which locations you've ignored and which items you've manually collected using the commands.
        These will be saved per seed and slot.
        """

    class SortingPriorties(dict):
        """Defines how entries on the tracker tab are grouped and sorted.
        Categories with the same value will be grouped together. Format is:
          "category1": priority1,
          "category2": priority2,
          etc.
        with each category on its own line and indented two spaces. Priority
        must be a positive number. The 'other' category will be used
        for all values you choose not to define. If 'other' is not given a
        priority, it will default to one more than the highest number given.
        Valid category names are: default, hinted, excluded, glitched,
        hinted_glitched, excluded_glitched, unconnected, and other."""

    class SortingMethod(str):
        """Defines whether locations on the tracker tab are sorted by their
        location name, their region name, the label shown on the screen,
        or by the APWorld being tracked. Note that it is valid to sort by
        regions even if they aren't visible. If apworld is selected but the
        apworld doesn't define a custom sort method, label sorting is
        used instead. If include_location_name is set to false, region
        sorting will always be used.
        Valid sorting methods are: location, region, label, apworld."""

    player_files_path: TrackerPlayersPath = TrackerPlayersPath("Players")
    include_region_name: RegionNameBool | bool = False
    include_location_name: LocationNameBool | bool = True
    hide_excluded_locations: HideExcluded | bool = False
    use_split_map_icons: UseSplitMapIcons | bool = True
    enforce_deferred_entrances: SettingDeferredEntranceMode | str = "default"
    display_glitched_logic: DisplayGlitchedLogic | bool = True
    save_entered_commands: SaveEnteredCommands | bool = True
    sorting_priorities: SortingPriorties | dict[str, int] = {}
    sorting_method: SortingMethod | str = "apworld"

class ItemLayoutSection:
    name: str
    items: list[str]
    orientation: Literal["tb", "lr"]
    cols: int
    rows: int
    item_size: tuple[int, int]
    item_width: int
    item_height: int

    def __init__(self, name: str, items: str | list[str],
                 orientation: Literal["tb", "lr"] = "lr",
                 cols: int = 5, rows: int = -1,
                 item_size: tuple[int, int] = (48,48)):
        self.name = name
        if isinstance(items, str):
            self.items = [ items ]
        else:
            self.items = items
        self.orientation = orientation
        self.cols = cols
        self.rows = rows
        self.item_size = item_size
        self.item_width = item_size[0]
        self.item_height = item_size[1]

class TrackerWorld(World):
    settings: ClassVar[TrackerSettings]
    settings_key = "universal_tracker"

    # to make auto world register happy so we can register our settings
    game = "Universal Tracker"
    hidden = True
    item_name_to_id = {}
    location_name_to_id = {}


class UTMapTabData:
    """The holding class for all the poptracker integration values"""

    map_page_folder: str
    """The name of the folder within the .apworld that contains the poptracker pack"""

    map_page_maps: list[str]
    """The relative paths within the map_page_folder of the map.json"""

    map_page_locations: list[str]
    """The relative paths within the map_page_folder of the location.json"""

    map_page_layouts: list[str]
    """The relative paths within the map_page_folder of the layout.json. Mutually exclusive with map_page_groups"""

    map_page_groups: list[tuple[str, list]]
    """Map page groups. Mutually exclusive with map_page_layouts"""

    item_page_items: list[str]
    """The relative paths within the map_page_folder of the items.json"""

    map_page_item_layouts_left: list[ItemLayoutSection]
    """A list of configuration objects describing the layout of the left item panel on the map page"""

    map_page_item_layouts_right: list[ItemLayoutSection]
    """A list of configuration objects describing the layout of the right item panel on the map page"""

    map_page_item_layouts_bottom: list[ItemLayoutSection]
    """A list of configuration objects describing the layout of the bottom item panel on the map page"""

    item_page_item_layouts: list[ItemLayoutSection]
    """A list of configuration objects describing the layout of the item tracker"""

    poptracker_item_mapping: dict[str, str]
    """Mapping from [poptracker item name : datapackage item name] """

    map_page_setting_key: str
    """Data storage key used to determine which page should be loaded"""

    map_page_index: Callable[[Any], int]
    """Function that gets called to map the data storage string to the map index"""

    external_pack_key: str
    """Settings key to get the path reference of the poptracker pack on user's filesystem"""

    poptracker_name_mapping: dict[str, int]
    """Mapping from [poptracker name : datapackage location id] """

    poptracker_entrance_mapping: dict[str, str]
    """Mapping from [poptracker name : ap entrance name] used for entrance tracking"""

    location_setting_key: str
    """Data storage key used to determine where to place the location indicator"""

    location_icon_coords: Callable[[int, Any], tuple[int,int,str]|list[tuple[int,int,str]]|None]
    """Function used to convert between the map and the value in data storage into coords (or none to hide it) the return is [x, y, override path string]"""

    nested_pack: bool
    """Used if the external pack is nested with an extra folder matching the file name (for github source release etc)"""

    def __init__(
            self, player_id, team_id, map_page_folder: str = "", map_page_maps: list[str] | str | None = None,
            map_page_locations: list[str] | str | None = None, map_page_layouts: list[str] | str | None = None,
            map_page_groups: list[tuple[str, list]] | None  = None, item_page_items: list[str] | str = "", 
            map_page_item_layouts_left: list[dict] | dict | None = None,
            map_page_item_layouts_right: list[dict] | dict | None = None,
            map_page_item_layouts_bottom: list[dict] | dict | None = None,
            item_page_item_layouts: list[dict] | dict | None = None,
            map_page_setting_key: str | None = None, map_page_index: Callable[[Any], int] | None = None,
            external_pack_key: str = "", poptracker_name_mapping: dict[str, int] | None = None,
            poptracker_item_mapping: dict[str, int] | None = None,
            location_setting_key: str|None = None,
            location_icon_coords: Callable[[int, Any], tuple[int,int]]|None= None,
            poptracker_entrance_mapping: dict[str, str]|None = None,
            nested_pack: bool=False, **kwargs):

        self.map_page_folder = map_page_folder
        if isinstance(map_page_maps, str):
            self.map_page_maps = [map_page_maps]
        elif isinstance(map_page_maps, list):
            self.map_page_maps = map_page_maps
        else:
            self.map_page_maps = []
        if isinstance(map_page_locations, str):
            self.map_page_locations = [map_page_locations]
        elif isinstance(map_page_locations, list):
            self.map_page_locations = map_page_locations
        else:
            self.map_page_locations = []
        if isinstance(map_page_layouts, str):
            self.map_page_layouts = [map_page_layouts]
        elif isinstance(map_page_layouts, list):
            self.map_page_layouts = map_page_layouts
        else:
            self.map_page_layouts = []
        self.map_page_groups = map_page_groups
        if isinstance(item_page_items, str):
            self.item_page_items = [item_page_items]
        else:
            self.item_page_items = item_page_items
        if isinstance(map_page_item_layouts_left, dict):
            self.map_page_item_layouts_left = [ ItemLayoutSection(**map_page_item_layouts_left) ]
        elif isinstance(map_page_item_layouts_left, list):
            self.map_page_item_layouts_left = [ ItemLayoutSection(**layout) for layout in map_page_item_layouts_left ]
        else:
            self.map_page_item_layouts_left = []
        if isinstance(map_page_item_layouts_right, dict):
            self.map_page_item_layouts_right = [ ItemLayoutSection(**map_page_item_layouts_right) ]
        elif isinstance(map_page_item_layouts_right, list):
            self.map_page_item_layouts_right = [ ItemLayoutSection(**layout) for layout in map_page_item_layouts_right ]
        else:
            self.map_page_item_layouts_right = []
        if isinstance(map_page_item_layouts_bottom, dict):
            self.map_page_item_layouts_bottom = [ ItemLayoutSection(**map_page_item_layouts_bottom) ]
        elif isinstance(map_page_item_layouts_bottom, list):
            self.map_page_item_layouts_bottom = [ ItemLayoutSection(**layout) for layout in map_page_item_layouts_bottom ]
        else:
            self.map_page_item_layouts_bottom = []
        if isinstance(item_page_item_layouts, dict):
            self.item_page_item_layouts = [ ItemLayoutSection(**item_page_item_layouts) ]
        elif isinstance(item_page_item_layouts, list):
            self.item_page_item_layouts = [ ItemLayoutSection(**layout) for layout in item_page_item_layouts ]
        else:
            self.item_page_item_layouts = []
        self.map_page_setting_key = map_page_setting_key
        if isinstance(self.map_page_setting_key, str):
            self.map_page_setting_key = self.map_page_setting_key.format(player=player_id, team=team_id)
        if map_page_index and callable(map_page_index):
            self.map_page_index = map_page_index
        else:
            self.map_page_index = lambda _: 0
        if poptracker_name_mapping:
            self.poptracker_name_mapping = poptracker_name_mapping
        else:
            self.poptracker_name_mapping = {}
        if poptracker_item_mapping:
            self.poptracker_item_mapping = poptracker_item_mapping
        else:
            self.poptracker_item_mapping = {}
        if poptracker_entrance_mapping:
            self.poptracker_entrance_mapping = poptracker_entrance_mapping
        else:
            self.poptracker_entrance_mapping = {}
        self.external_pack_key = external_pack_key
        self.location_setting_key = location_setting_key
        if isinstance(self.location_setting_key, str):
            self.location_setting_key = self.location_setting_key.format(player=player_id, team=team_id)
        print(self.location_setting_key)
        if location_icon_coords and callable(location_icon_coords):
            self.location_icon_coords = location_icon_coords
        else:
            self.location_icon_coords = lambda _,__: None
        self.nested_pack = nested_pack


icon_paths["ut_ico"] = f"ap:{__name__}/icon.png"
components.append(Component("Universal Tracker", None, func=launch_client, component_type=Type.CLIENT, icon="ut_ico"))
