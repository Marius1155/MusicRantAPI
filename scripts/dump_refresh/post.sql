--
-- PostgreSQL database dump
--

\restrict aNSBv3WQF1FihHqMld0crfVOAvaReJWYDIWZ3D2aqRAPpb4La1p5pafgQqKnpSN

-- Dumped from database version 16.14
-- Dumped by pg_dump version 16.16

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

--
-- Name: area area_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.area
    ADD CONSTRAINT area_pkey PRIMARY KEY (id);


--
-- Name: artist_credit_name artist_credit_name_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.artist_credit_name
    ADD CONSTRAINT artist_credit_name_pkey PRIMARY KEY (artist_credit, "position");


--
-- Name: artist artist_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.artist
    ADD CONSTRAINT artist_pkey PRIMARY KEY (id);


--
-- Name: artist_tag artist_tag_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.artist_tag
    ADD CONSTRAINT artist_tag_pkey PRIMARY KEY (artist, tag);


--
-- Name: artist_type artist_type_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.artist_type
    ADD CONSTRAINT artist_type_pkey PRIMARY KEY (id);


--
-- Name: gender gender_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.gender
    ADD CONSTRAINT gender_pkey PRIMARY KEY (id);


--
-- Name: genre genre_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.genre
    ADD CONSTRAINT genre_pkey PRIMARY KEY (id);


--
-- Name: isrc isrc_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.isrc
    ADD CONSTRAINT isrc_pkey PRIMARY KEY (id);


--
-- Name: l_artist_url l_artist_url_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_artist_url
    ADD CONSTRAINT l_artist_url_pkey PRIMARY KEY (id);


--
-- Name: l_recording_url l_recording_url_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_recording_url
    ADD CONSTRAINT l_recording_url_pkey PRIMARY KEY (id);


--
-- Name: l_recording_work l_recording_work_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_recording_work
    ADD CONSTRAINT l_recording_work_pkey PRIMARY KEY (id);


--
-- Name: l_release_group_url l_release_group_url_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_release_group_url
    ADD CONSTRAINT l_release_group_url_pkey PRIMARY KEY (id);


--
-- Name: l_release_url l_release_url_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_release_url
    ADD CONSTRAINT l_release_url_pkey PRIMARY KEY (id);


--
-- Name: label label_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.label
    ADD CONSTRAINT label_pkey PRIMARY KEY (id);


--
-- Name: link link_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.link
    ADD CONSTRAINT link_pkey PRIMARY KEY (id);


--
-- Name: link_type link_type_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.link_type
    ADD CONSTRAINT link_type_pkey PRIMARY KEY (id);


--
-- Name: medium_format medium_format_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.medium_format
    ADD CONSTRAINT medium_format_pkey PRIMARY KEY (id);


--
-- Name: medium medium_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.medium
    ADD CONSTRAINT medium_pkey PRIMARY KEY (id);


--
-- Name: recording_gid_redirect recording_gid_redirect_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.recording_gid_redirect
    ADD CONSTRAINT recording_gid_redirect_pkey PRIMARY KEY (gid);


--
-- Name: recording recording_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.recording
    ADD CONSTRAINT recording_pkey PRIMARY KEY (id);


--
-- Name: recording_tag recording_tag_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.recording_tag
    ADD CONSTRAINT recording_tag_pkey PRIMARY KEY (recording, tag);


--
-- Name: release_country release_country_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_country
    ADD CONSTRAINT release_country_pkey PRIMARY KEY (release, country);


--
-- Name: release_group_gid_redirect release_group_gid_redirect_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_gid_redirect
    ADD CONSTRAINT release_group_gid_redirect_pkey PRIMARY KEY (gid);


--
-- Name: release_group_meta release_group_meta_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_meta
    ADD CONSTRAINT release_group_meta_pkey PRIMARY KEY (id);


--
-- Name: release_group release_group_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group
    ADD CONSTRAINT release_group_pkey PRIMARY KEY (id);


--
-- Name: release_group_primary_type release_group_primary_type_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_primary_type
    ADD CONSTRAINT release_group_primary_type_pkey PRIMARY KEY (id);


--
-- Name: release_group_secondary_type_join release_group_secondary_type_join_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_secondary_type_join
    ADD CONSTRAINT release_group_secondary_type_join_pkey PRIMARY KEY (release_group, secondary_type);


--
-- Name: release_group_secondary_type release_group_secondary_type_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_secondary_type
    ADD CONSTRAINT release_group_secondary_type_pkey PRIMARY KEY (id);


--
-- Name: release_group_tag release_group_tag_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_tag
    ADD CONSTRAINT release_group_tag_pkey PRIMARY KEY (release_group, tag);


--
-- Name: release_label release_label_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_label
    ADD CONSTRAINT release_label_pkey PRIMARY KEY (id);


--
-- Name: release release_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release
    ADD CONSTRAINT release_pkey PRIMARY KEY (id);


--
-- Name: release_unknown_country release_unknown_country_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_unknown_country
    ADD CONSTRAINT release_unknown_country_pkey PRIMARY KEY (release);


--
-- Name: replication_control replication_control_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.replication_control
    ADD CONSTRAINT replication_control_pkey PRIMARY KEY (id);


--
-- Name: tag tag_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.tag
    ADD CONSTRAINT tag_pkey PRIMARY KEY (id);


--
-- Name: track track_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.track
    ADD CONSTRAINT track_pkey PRIMARY KEY (id);


--
-- Name: url url_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.url
    ADD CONSTRAINT url_pkey PRIMARY KEY (id);


--
-- Name: work work_pkey; Type: CONSTRAINT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.work
    ADD CONSTRAINT work_pkey PRIMARY KEY (id);


--
-- Name: area_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX area_idx_gid ON musicbrainz.area USING btree (gid);


--
-- Name: area_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX area_idx_name ON musicbrainz.area USING btree (name);


--
-- Name: artist_credit_name_idx_artist; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_credit_name_idx_artist ON musicbrainz.artist_credit_name USING btree (artist);


--
-- Name: artist_idx_area; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_idx_area ON musicbrainz.artist USING btree (area);


--
-- Name: artist_idx_begin_area; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_idx_begin_area ON musicbrainz.artist USING btree (begin_area);


--
-- Name: artist_idx_end_area; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_idx_end_area ON musicbrainz.artist USING btree (end_area);


--
-- Name: artist_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX artist_idx_gid ON musicbrainz.artist USING btree (gid);


--
-- Name: artist_idx_lower_unaccent_name_comment; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_idx_lower_unaccent_name_comment ON musicbrainz.artist USING btree (lower(musicbrainz.musicbrainz_unaccent((name)::text)), lower(musicbrainz.musicbrainz_unaccent((comment)::text)));


--
-- Name: artist_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_idx_name ON musicbrainz.artist USING btree (name);


--
-- Name: artist_idx_null_comment; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX artist_idx_null_comment ON musicbrainz.artist USING btree (name) WHERE (comment IS NULL);


--
-- Name: artist_idx_sort_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_idx_sort_name ON musicbrainz.artist USING btree (sort_name);


--
-- Name: artist_idx_uniq_name_comment; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX artist_idx_uniq_name_comment ON musicbrainz.artist USING btree (name, comment) WHERE (comment IS NOT NULL);


--
-- Name: artist_tag_idx_tag; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX artist_tag_idx_tag ON musicbrainz.artist_tag USING btree (tag);


--
-- Name: artist_type_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX artist_type_idx_gid ON musicbrainz.artist_type USING btree (gid);


--
-- Name: gender_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX gender_idx_gid ON musicbrainz.gender USING btree (gid);


--
-- Name: genre_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX genre_idx_gid ON musicbrainz.genre USING btree (gid);


--
-- Name: genre_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX genre_idx_name ON musicbrainz.genre USING btree (lower((name)::text));


--
-- Name: isrc_idx_isrc; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX isrc_idx_isrc ON musicbrainz.isrc USING btree (isrc);


--
-- Name: isrc_idx_isrc_recording; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX isrc_idx_isrc_recording ON musicbrainz.isrc USING btree (isrc, recording);


--
-- Name: isrc_idx_recording; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX isrc_idx_recording ON musicbrainz.isrc USING btree (recording);


--
-- Name: ix_artist_last_updated; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX ix_artist_last_updated ON musicbrainz.artist USING btree (last_updated);


--
-- Name: ix_medium_last_updated; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX ix_medium_last_updated ON musicbrainz.medium USING btree (last_updated);


--
-- Name: ix_recording_last_updated; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX ix_recording_last_updated ON musicbrainz.recording USING btree (last_updated);


--
-- Name: ix_release_group_last_updated; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX ix_release_group_last_updated ON musicbrainz.release_group USING btree (last_updated);


--
-- Name: ix_release_last_updated; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX ix_release_last_updated ON musicbrainz.release USING btree (last_updated);


--
-- Name: ix_track_last_updated; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX ix_track_last_updated ON musicbrainz.track USING btree (last_updated);


--
-- Name: l_artist_url_idx_entity1; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX l_artist_url_idx_entity1 ON musicbrainz.l_artist_url USING btree (entity1);


--
-- Name: l_artist_url_idx_uniq; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX l_artist_url_idx_uniq ON musicbrainz.l_artist_url USING btree (entity0, entity1, link, link_order);


--
-- Name: l_recording_url_idx_entity1; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX l_recording_url_idx_entity1 ON musicbrainz.l_recording_url USING btree (entity1);


--
-- Name: l_recording_url_idx_uniq; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX l_recording_url_idx_uniq ON musicbrainz.l_recording_url USING btree (entity0, entity1, link, link_order);


--
-- Name: l_recording_work_idx_entity1; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX l_recording_work_idx_entity1 ON musicbrainz.l_recording_work USING btree (entity1);


--
-- Name: l_recording_work_idx_uniq; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX l_recording_work_idx_uniq ON musicbrainz.l_recording_work USING btree (entity0, entity1, link, link_order);


--
-- Name: l_release_group_url_idx_entity1; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX l_release_group_url_idx_entity1 ON musicbrainz.l_release_group_url USING btree (entity1);


--
-- Name: l_release_group_url_idx_uniq; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX l_release_group_url_idx_uniq ON musicbrainz.l_release_group_url USING btree (entity0, entity1, link, link_order);


--
-- Name: l_release_url_idx_entity1; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX l_release_url_idx_entity1 ON musicbrainz.l_release_url USING btree (entity1);


--
-- Name: l_release_url_idx_uniq; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX l_release_url_idx_uniq ON musicbrainz.l_release_url USING btree (entity0, entity1, link, link_order);


--
-- Name: label_idx_area; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX label_idx_area ON musicbrainz.label USING btree (area);


--
-- Name: label_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX label_idx_gid ON musicbrainz.label USING btree (gid);


--
-- Name: label_idx_lower_unaccent_name_comment; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX label_idx_lower_unaccent_name_comment ON musicbrainz.label USING btree (lower(musicbrainz.musicbrainz_unaccent((name)::text)), lower(musicbrainz.musicbrainz_unaccent((comment)::text)));


--
-- Name: label_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX label_idx_name ON musicbrainz.label USING btree (name);


--
-- Name: label_idx_null_comment; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX label_idx_null_comment ON musicbrainz.label USING btree (name) WHERE (comment IS NULL);


--
-- Name: label_idx_uniq_name_comment; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX label_idx_uniq_name_comment ON musicbrainz.label USING btree (name, comment) WHERE (comment IS NOT NULL);


--
-- Name: link_idx_type_attr; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX link_idx_type_attr ON musicbrainz.link USING btree (link_type, attribute_count);


--
-- Name: link_type_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX link_type_idx_gid ON musicbrainz.link_type USING btree (gid);


--
-- Name: medium_format_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX medium_format_idx_gid ON musicbrainz.medium_format USING btree (gid);


--
-- Name: medium_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX medium_idx_gid ON musicbrainz.medium USING btree (gid);


--
-- Name: medium_idx_release_position; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX medium_idx_release_position ON musicbrainz.medium USING btree (release, "position");


--
-- Name: medium_idx_track_count; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX medium_idx_track_count ON musicbrainz.medium USING btree (track_count);


--
-- Name: recording_gid_redirect_idx_new_id; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX recording_gid_redirect_idx_new_id ON musicbrainz.recording_gid_redirect USING btree (new_id);


--
-- Name: recording_idx_artist_credit; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX recording_idx_artist_credit ON musicbrainz.recording USING btree (artist_credit);


--
-- Name: recording_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX recording_idx_gid ON musicbrainz.recording USING btree (gid);


--
-- Name: recording_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX recording_idx_name ON musicbrainz.recording USING btree (name);


--
-- Name: recording_tag_idx_tag; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX recording_tag_idx_tag ON musicbrainz.recording_tag USING btree (tag);


--
-- Name: release_country_idx_country; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_country_idx_country ON musicbrainz.release_country USING btree (country);


--
-- Name: release_group_gid_redirect_idx_new_id; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_group_gid_redirect_idx_new_id ON musicbrainz.release_group_gid_redirect USING btree (new_id);


--
-- Name: release_group_idx_artist_credit; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_group_idx_artist_credit ON musicbrainz.release_group USING btree (artist_credit);


--
-- Name: release_group_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX release_group_idx_gid ON musicbrainz.release_group USING btree (gid);


--
-- Name: release_group_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_group_idx_name ON musicbrainz.release_group USING btree (name);


--
-- Name: release_group_primary_type_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX release_group_primary_type_idx_gid ON musicbrainz.release_group_primary_type USING btree (gid);


--
-- Name: release_group_secondary_type_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX release_group_secondary_type_idx_gid ON musicbrainz.release_group_secondary_type USING btree (gid);


--
-- Name: release_group_tag_idx_tag; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_group_tag_idx_tag ON musicbrainz.release_group_tag USING btree (tag);


--
-- Name: release_idx_artist_credit; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_idx_artist_credit ON musicbrainz.release USING btree (artist_credit);


--
-- Name: release_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX release_idx_gid ON musicbrainz.release USING btree (gid);


--
-- Name: release_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_idx_name ON musicbrainz.release USING btree (name);


--
-- Name: release_idx_release_group; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_idx_release_group ON musicbrainz.release USING btree (release_group);


--
-- Name: release_label_idx_label; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_label_idx_label ON musicbrainz.release_label USING btree (label);


--
-- Name: release_label_idx_release; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX release_label_idx_release ON musicbrainz.release_label USING btree (release);


--
-- Name: tag_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX tag_idx_name ON musicbrainz.tag USING btree (name);


--
-- Name: track_idx_artist_credit; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX track_idx_artist_credit ON musicbrainz.track USING btree (artist_credit);


--
-- Name: track_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX track_idx_gid ON musicbrainz.track USING btree (gid);


--
-- Name: track_idx_medium_position; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX track_idx_medium_position ON musicbrainz.track USING btree (medium, "position");


--
-- Name: track_idx_recording; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX track_idx_recording ON musicbrainz.track USING btree (recording);


--
-- Name: url_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX url_idx_gid ON musicbrainz.url USING btree (gid);


--
-- Name: url_idx_url; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX url_idx_url ON musicbrainz.url USING btree (url);


--
-- Name: work_idx_gid; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE UNIQUE INDEX work_idx_gid ON musicbrainz.work USING btree (gid);


--
-- Name: work_idx_name; Type: INDEX; Schema: musicbrainz; Owner: mb
--

CREATE INDEX work_idx_name ON musicbrainz.work USING btree (name);


--
-- PostgreSQL database dump complete
--

\unrestrict aNSBv3WQF1FihHqMld0crfVOAvaReJWYDIWZ3D2aqRAPpb4La1p5pafgQqKnpSN

