import * as echarts from 'echarts/core';
import {BarChart, LineChart} from 'echarts/charts';
import {GridComponent, TooltipComponent, LegendComponent, DataZoomComponent, AxisPointerComponent, MarkPointComponent, MarkLineComponent, MarkAreaComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';

// Only register the chart types and controls used by this application.
echarts.use([BarChart, LineChart, GridComponent, TooltipComponent, LegendComponent, DataZoomComponent, AxisPointerComponent, MarkPointComponent, MarkLineComponent, MarkAreaComponent, CanvasRenderer]);
export {echarts};
