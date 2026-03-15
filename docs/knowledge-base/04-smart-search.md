# Smart Search

## What is Smart Search?
Smart Search lets you query past detections across all cameras using a combination of filters: object type, camera, date range, and minimum confidence level. Results appear as a thumbnail grid, and clicking any result opens a detail panel with the full image or video clip.

## What problem does it solve?
When an incident happens (a stolen package, a suspicious visitor), you need to go back and find the exact moment it was captured. Scrolling through a chronological alert list is slow. Smart Search lets you narrow down in seconds: "Show me all people detected by the front door camera last Tuesday with at least 70% confidence."

## How to use

### Opening the filter panel
1. Navigate to **Smart Search** in the sidebar.
2. The filter panel is visible by default. Toggle it with the **Filters** button in the top-right corner.

### Available filters
| Filter | Options | Notes |
|--------|---------|-------|
| **Object Type** | All Types, person, vehicle, car, truck, bicycle, animal, package | Filters by the detection class. "All Types" shows everything. |
| **Camera** | All Cameras, or a specific camera by name | Dropdown populated from your configured cameras. |
| **From / To** | Date pickers | Select a start and end date to narrow the time window. |
| **Min Confidence** | Slider from 0% to 100% (default 50%) | Only detections at or above this threshold appear in results. |

### Running a search
1. Set your desired filters.
2. Click the **Search** button. Results load into the thumbnail grid below.
3. The result count is shown above the grid (e.g., "42 results found").
4. Click **Clear Filters** to reset all filters and search again.

### Viewing results
- **Thumbnail grid** — Each result shows a thumbnail image (if available), the detection type, a confidence badge, and the timestamp.
- A small **play icon** appears on thumbnails that have an associated video clip.
- Click any thumbnail to open the **detail panel** on the right, which shows the video clip (or full image) along with confidence, severity, camera name, and exact time.

## Tradeoffs
- Search results are capped at 100 entries per query. If you get exactly 100 results, there may be more matches — narrow your filters further.
- Date-range filtering is applied client-side in the current implementation. Very large result sets may take a moment to filter.
- Thumbnails are only available for alerts that had clip saving enabled at the time of detection. Older alerts captured before clip saving was turned on will show a placeholder icon.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| "No detections found" with broad filters | The system may not have processed any detections yet. Verify cameras are online in Settings > Cameras and that the detection pipeline is running. |
| Confidence slider set to 0% but still no results | This means no alerts exist at all. Check the Alerts page for confirmation. |
| Thumbnails show a generic icon instead of an image | The clip or thumbnail file may have been deleted by retention cleanup, or clip saving was not enabled when the alert was created. |
| Search is slow to return results | Large result sets take longer to process. Try narrowing the date range or selecting a specific camera. |
| Video clip won't play in the detail panel | Check that your browser supports the video format (MP4/H.264). Try Chrome or Firefox. |
