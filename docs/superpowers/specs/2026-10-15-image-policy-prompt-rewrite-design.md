# Image policy prompt rewrite design

## Goal

Prevent a scene-image task from failing solely because a provider rejects its prompt for policy review.

## Trigger

Only policy-like image failures trigger this fallback: HTTP 477 or error text that identifies review, safety, moderation, policy, restricted, or sensitive content.  Capacity and transport failures such as HTTP 503 retain the existing retry behavior and never call the text API.

## Flow

After the normal scene-image request is rejected for policy reasons, call the configured text API once.  The request includes the rejected prompt and asks for one English image prompt that preserves story setting, cast identity, composition, art style, and emotional intent while replacing direct harm, sexualized content, graphic material, or age-sensitive details with a family-friendly symbolic depiction.  Submit the returned prompt once to the same image backend.

## Persistence and failure handling

Store the original prompt, rewritten prompt, triggering error, and retry outcome in `prompts.json`.  If the text API or the rewritten image request fails, preserve the original image failure flow; no further text rewriting is attempted for that scene.

## Controls and validation

Add enabled-by-default settings for the fallback and its single rewrite limit.  Test that a policy failure invokes one rewrite and records it, while a 503 does not invoke the text API.
