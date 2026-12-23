# APWorld integration

This document describes the changes you need to make to fully integrate your APWorld with Universal Tracker (UT). It assumes you are already familiar with the basics of how UT works. If you haven't already, read through the [re-gen-passthrough](re-gen-passthrough.md) document.

The examples listed in this document are high-level. For reference implementations for these different features take a look at the [UT Integration Library](https://discord.com/channels/731205301247803413/1367996449270530080/1367997223991902219) thread in the AP discord.

## Providing information during generation

UT does not have access to the seed used during the original generation. This means that any randomization that is not a direct result of YAML options or AP items will not be the same when UT runs and must be provided in slot data. This can include entrance rando, level order, starting location, or similar options that don't use items directly.

Best practice is to pass these randomized results into `fill_slot_data`.

```python
    def fill_slot_data(self) -> dict[str, Any]:
        return {
            "starting_location": self.starting_location,
            "entrances": self.randomized_entrances, # eg the result of calling randomize_entrances(...).pairings
            # Add any as needed
        }
```

## Loading provided information

You can access the slot data from the original generation by defining an `interpret_slot_data` function in your world. UT will call this function once connected to the multiworld with the slot data it received from that slot. Using this data, you can adjust any world state that affects your rules, such as world instance attributes or entrance connections.

```python
    def interpret_slot_data(self, slot_data: dict[str, Any]) -> None:
        if "starting_location" in slot_data:
            self.origin_region_name = slot_data["starting_location"]

        if "entrances" in slot_data:
            # Update entrance connections for ER
            entrances = {
                entrance.name: entrance
                for region in self.get_regions()
                for entrance in region.entrances
            }
            for source_exit, target_entrance in slot_data["entrances"]:
                entrances[source_exit].connected_region = entrances[target_entrance].parent_region
```

You may also want to adjust your world's behaviour in other functions to reduce the amount of work you need to do in `interpret_slot_data`. To do so, you can check the `generation_is_fake` attribute on the `multiworld` object, which will be `True` if your world is generating inside UT. You can use this to skip doing things that will be handled by `interpret_slot_data` later, or to run code that would normally be skipped based on options. For example, you can create every possible location and let UT filter them out to just what exists from the server so you don't need to worry about creating them later.

```python
    def create_regions(self) -> None:
        is_ut = getattr(self.multiworld, "generation_is_fake", False)
        if self.randomly_rolled_property == 1 or is_ut:
            # This location will always be created by UT regardless of what UT happens to roll
            self.create_location(...)
```

## "Glitched" Logic

Some apworlds that define "soft" logic or otherwise have reason to tell the player that a location might be "physically" reachable, even if it's not "logically" reachable, can use the UT implementation of "glitched logic"

By defining a `glitches_item_name` 

```python
class MyWorld(World):
    glitches_item_name = "Being Good"
```

And then using them in rules
```python

    self.set_rule(loc, Or(Has("Swords",2), Has("Being Good")))
```

UT will then create an event item with the provided name, and all locations that enter logic after it's collected will be considered "glitched accessable"

*Note*: Make sure your `create_item` can create that event item

## Generating without a YAML

You can also make it so a YAML is not required to generate for your world. To do so, you must first store all options that affect generation in your slot data. Take care not to include options that don't affect generation and aren't useful for the game client.

```python
    def fill_slot_data(self) -> dict[str, Any]:
        return {
            # Keep other randomized results as above
            "options": self.options.as_dict("randomize_things", "randomize_stuff", "logic_difficulty"),
        }
```

To make implementation simpler, instead of the large amount of adjustments you'd likely have to make in `interpret_slot_data`, you can instead turn it into a static method that simply returns the slot data. This will inform UT that instead of doing an initial generation when it opens, it will do a regeneration once connected to the multiworld.

```python
    @staticmethod
    def interpret_slot_data(slot_data: dict[str, Any]) -> dict[str, Any]:
        # Trigger a regen in UT
        return slot_data
```

During the regeneration, you can access the slot data via `re_gen_passthrough` on the multiworld object. Early in the generation you can inspect this object to set any instance attributes or options needed from the slot data so your later functions will behave as expected.

```python
    def generate_early(self) -> None:
        re_gen_passthrough = getattr(self.multiworld, "re_gen_passthrough", {})
        if re_gen_passthrough and self.game in re_gen_passthrough:
            # Get the passed through slot data from the real generation
            slot_data: dict[str, Any] = re_gen_passthrough[self.game]

            slot_options: dict[str, Any] = slot_data.get("options", {})
            # Set all your options here instead of getting them from the yaml
            for key, value in slot_options.items():
                opt: Optional[Option] = getattr(self.options, key, None)
                if opt is not None:
                    # Potential easy mistake when setting options by iterating over slot data "blindly" like this
                    # Simply setting .value would fail for OptionSets, since those have to be serialized to a list instead of a set.
                    # Using set_attr() and from_any() like this will work generically for any option type.
                    # If you're setting the options explictly you can just set the .value by casting the data from slot data to a set 
                    setattr(self.options, key, opt.from_any(value))
```

The last thing you can do is inform UT that your world can generate without a YAML. This is not necessary to do, but it may be convenient. It does mean that someone cannot edit their local YAML to see what would have been in logic had they chosen different options.

```python
class MyWorld(World):
    ut_can_gen_without_yaml = True
```

## Deferred Entrances

UT allows worlds to create "hanging" entrances and "defer" connecting them until the player physically takes the entrance.

The intent for this is either to prevent spoiling Entrance Randomization or to mock the poptracker functionality of watching datastorage for the player doing things that normally would be implemented as logical events.

The first step is for worlds to define a list of keys under the world attribute `found_entrances_datastorage_key` a single key can also be defined as just a string.

Second the world should define a function `reconnect_found_entrances(self,found_key,data_storage_value)` that will be provided the datastorage key that was triggered and the value provided by the client.

Finally the world should check the value of `multiworld.enforce_deferred_connections`

This will one of the following values:

 * "on"      : In this case worlds that support deferred entrances are expected to use them
 * "off"     : In this case worlds that support deferred entrances are expected to **not** use them
 * "default" : In this case worlds that support deferred entrances are allowed to decide to use them or not

## Logic explantion

UT allows worlds to define three methods that will override the default UT methods for explaining/debuging logic

The first is an override for the `/get_logical_path` command

By default UT will provide a list of the entrances that are expected to take in order to get to the region/location, however if a world wants to they can replace this functionality by defining a function named `get_logical_path` on the world, e.g.

```python
    def get_logical_path(self, target_name: str, state: CollectionState) -> list[JSONMessagePart]:
        return [{"type":"text","text":"Just go get it"}]
```

The second is an override for the `/explain` command

By default UT will provide a function that will use the rule builder api to explain the logic for a specific location, however if a world wants to they can replace this functionality by defining a function named `explain_rule` on the world, e.g.

```python
    def explain_rule(self, target_name: str, state: CollectionState) -> list[JSONMessagePart]:
        return [{"type":"text","text":"You gotta pick it up"}]
```

Finally there is an override for the normally non-functional `/explain_more` command, This is mostly used for worlds that have logic that either forks or is too complicated for a single message, requiring some statful memory on the world to modify the output.

```python
    def explain_more(self, target_name: str, state: CollectionState) -> list[JSONMessagePart]:
        if self.last_command == "cursed idol":
            return [{"type":"text","text":"Once you pick it up, run"}]
        else:
            return None
```

### Sub-Commands

For all of these overrides, if the world returns None it will be defaulted to the normal UT response, this allows for making "sub-commands" by looking at the `target_name` and parsing it as a command

```python
    def explain_rule(self, target_name: str, state: CollectionState) -> list[JSONMessagePart]:
        if target_name.starts_with("where "):
            return [{"type":"text","text",f"{target_name[6:]} can be found by looking at the map"}]
        else:
            return None
```

### Explain Path

There is a fourth much less powerful, but still useful override that UT allows worlds to define, `explain_path`. This will be given an *entrance* and a state and be asked how to format it for the default `get_logical_path` implementation

```python
    def explain_path(self, entrance: Entrance, state: CollectionState) -> list[JSONMessagePart]:
        l_return = [{"type":"color","color":"green","text":entrance.name},{"type":"text","text":" -> "}]
        l_return.extend(entrance.access_rule.explain_json(state))
        return l_return
```

Unlike the other overrides this one has *two* different special return values, if the function returns None the entrance is skipped in the pathing, if it returns a non-None falsy the normal printing is used

In addition worlds can define `explain_spot` which is similar but lets worlds override the final Location rule in `get_logical_path`

```python
    def explain_spot(self, location: Location, state: CollectionState) -> list[JSONMessagePart]:
        l_return = [{"type":"color","color":"purple","text":location.name},{"type":"text","text":" :\n"}]
        l_return.extend(location.access_rule.explain_json(state))
        return l_return
```

## Custom Sorting

UT allows worlds to define a custom sorting method that can be used in place of UT's default sorting methods when the user sets their `sorting_method` to `apworld` in host.yaml. This is also the default value, so users will get this benefit by default if you implement it. (If you don't, UT will fall back to sorting based on the existing label.) 

To implement a custom sort, you will need to override the `custom_ut_sort` function:

```python
    def custom_ut_sort(self, region_label: str, location_label: str) -> str | int:
        sorting_key: str | int = ... #create a key that is used to sort locations instead of the region/location names 
        return sorting_key
```
This function will be used as the sorting key in the call to sort locations on the tracker tab. You may find this useful if there's a meaningful way to sort your locations that isn't alphabetical.


## Fuzzer hooks

UT provides two Hooks for the amazing [Fuzzer](https://github.com/Eijebong/Archipelago-fuzzer) utility, one (`worlds.tracker.fuzzer_hook:Hook`) that tests for UT compliance, and another (`worlds.tracker.fuzzer_hook:YamllessHook`) that tests for Yamlless UT compliance

For more information about the Fuzzer, and how to use fuzzer hooks with it, see their documentation