import React, { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import * as d3 from 'd3';
import { influenceApi, money, nm } from './influenceApi';

/** Force-directed web around one person. Click a node to follow it. */

const EDGE_COLOURS = {
  candidate_donation: 'var(--edge-money)',
  party_donation: 'var(--edge-money)',
  meeting: 'var(--edge-meeting)',
};
const edgeColour = (t) => EDGE_COLOURS[t] || (t.startsWith('company:') ? 'var(--edge-company)' : 'var(--edge-interest)');
const edgeLabel = (t) => t.replace('interest:', '').replace('company:', '').replace(/_/g, ' ');

export default function InfluenceGraph({ personId, hops }) {
  const ref = useRef(null);
  const navigate = useNavigate();
  const [info, setInfo] = useState('');

  useEffect(() => {
    let sim;
    const svgEl = ref.current;
    influenceApi('/influence/graph', { person_id: personId, hops }).then(({ nodes, links }) => {
      const width = svgEl.clientWidth || 800;
      const height = 520;
      const svg = d3.select(svgEl).attr('viewBox', [0, 0, width, height]);
      svg.selectAll('*').remove();
      setInfo(`${nodes.length} nodes · ${links.length} ties`);
      if (!nodes.length) return;
      nodes.forEach((n) => { if (n.type === 'person') { const [f, ...l] = n.label.split(' '); n.label = nm({ first_name: f, last_name: l.join(' ') }); } });
      const ids = new Set(nodes.map((n) => n.id));
      const data = links.filter((l) => ids.has(l.source) && ids.has(l.target)).map((l) => ({ ...l }));

      const g = svg.append('g');
      svg.call(d3.zoom().scaleExtent([0.3, 4]).on('zoom', (e) => g.attr('transform', e.transform)));

      const link = g.append('g').selectAll('line').data(data).join('line')
        .attr('stroke', (d) => edgeColour(d.type))
        .attr('stroke-opacity', 0.75)
        .attr('stroke-width', (d) => 1 + Math.min(5, Math.log10(1 + (d.amount || 0)) / 1.2 + Math.log2(d.count)))
        .attr('stroke-dasharray', (d) => (d.review_status === 'unreviewed' ? '4 3' : null));
      link.append('title').text((d) => `${edgeLabel(d.type)}${d.count > 1 ? ` ×${d.count}` : ''}${d.amount ? ` · ${money(d.amount)}` : ''}${d.last_year ? ` · ${d.last_year}` : ''}`);

      const node = g.append('g').selectAll('g').data(nodes).join('g').style('cursor', 'pointer')
        .on('click', (_, d) => {
          const [type, id] = d.id.split(':');
          navigate(type === 'person' ? `/influence?person=${id}` : `/influence?org=${id}`);
        });
      node.append('circle')
        .attr('r', (d) => (d.focus ? 14 : d.type === 'person' ? 9 : 6))
        .attr('class', (d) => `node-${d.type}${d.is_minister ? ' node-minister' : ''}${d.focus ? ' node-focus' : ''}`);
      node.append('text').text((d) => (d.label.length > 32 ? `${d.label.slice(0, 30)}…` : d.label))
        .attr('x', 11).attr('y', 4).attr('class', 'node-label');
      node.append('title').text((d) => d.label + (d.party ? ` (${d.party})` : ''));

      sim = d3.forceSimulation(nodes)
        .force('link', d3.forceLink(data).id((d) => d.id).distance(110))
        .force('charge', d3.forceManyBody().strength(-320))
        .force('center', d3.forceCenter(width / 2, height / 2))
        .force('collide', d3.forceCollide(18))
        .on('tick', () => {
          link.attr('x1', (d) => d.source.x).attr('y1', (d) => d.source.y).attr('x2', (d) => d.target.x).attr('y2', (d) => d.target.y);
          node.attr('transform', (d) => `translate(${d.x},${d.y})`);
        });
      node.call(d3.drag()
        .on('start', (e, d) => { if (!e.active) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; })
        .on('drag', (e, d) => { d.fx = e.x; d.fy = e.y; })
        .on('end', (e, d) => { if (!e.active) sim.alphaTarget(0); d.fx = null; d.fy = null; }));
    }).catch((e) => setInfo(e.message));
    return () => sim && sim.stop();
  }, [personId, hops, navigate]);

  return (
    <div className="inf-graph-wrap">
      <div className="inf-graph-legend">
        <span><i style={{ background: 'var(--edge-interest)' }} /> declared interest</span>
        <span><i style={{ background: 'var(--edge-money)' }} /> donation</span>
        <span><i style={{ background: 'var(--edge-meeting)' }} /> diary meeting</span>
        <span><i style={{ background: 'var(--edge-company)' }} /> director / shareholder</span>
        <span className="muted">dashed = unreviewed · {info}</span>
      </div>
      <svg ref={ref} className="inf-graph" role="img" aria-label="Network of ties" />
    </div>
  );
}
