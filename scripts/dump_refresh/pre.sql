--
-- PostgreSQL database dump
--

\restrict tCPxcOqEwKQNwluU6crVBel3oaAMa54rkqronWzReTJMLqGVfHxTeAXUS4Na7PM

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

SET default_table_access_method = heap;

--
-- Name: medium; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.medium (
    id integer NOT NULL,
    release integer NOT NULL,
    "position" integer NOT NULL,
    format integer,
    name character varying DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    track_count integer DEFAULT 0 NOT NULL,
    gid uuid NOT NULL,
    CONSTRAINT medium_edits_pending_check CHECK ((edits_pending >= 0))
);


ALTER TABLE musicbrainz.medium OWNER TO mb;

--
-- Name: area; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.area (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    type integer,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    begin_date_year smallint,
    begin_date_month smallint,
    begin_date_day smallint,
    end_date_year smallint,
    end_date_month smallint,
    end_date_day smallint,
    ended boolean DEFAULT false NOT NULL,
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    CONSTRAINT area_check CHECK (((((end_date_year IS NOT NULL) OR (end_date_month IS NOT NULL) OR (end_date_day IS NOT NULL)) AND (ended = true)) OR ((end_date_year IS NULL) AND (end_date_month IS NULL) AND (end_date_day IS NULL)))),
    CONSTRAINT area_edits_pending_check CHECK ((edits_pending >= 0))
);


ALTER TABLE musicbrainz.area OWNER TO mb;

--
-- Name: area_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.area_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.area_id_seq OWNER TO mb;

--
-- Name: area_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.area_id_seq OWNED BY musicbrainz.area.id;


--
-- Name: artist; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.artist (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    sort_name character varying NOT NULL,
    begin_date_year smallint,
    begin_date_month smallint,
    begin_date_day smallint,
    end_date_year smallint,
    end_date_month smallint,
    end_date_day smallint,
    type integer,
    area integer,
    gender integer,
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    ended boolean DEFAULT false NOT NULL,
    begin_area integer,
    end_area integer,
    CONSTRAINT artist_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT artist_ended_check CHECK (((((end_date_year IS NOT NULL) OR (end_date_month IS NOT NULL) OR (end_date_day IS NOT NULL)) AND (ended = true)) OR ((end_date_year IS NULL) AND (end_date_month IS NULL) AND (end_date_day IS NULL))))
);


ALTER TABLE musicbrainz.artist OWNER TO mb;

--
-- Name: artist_credit_name; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.artist_credit_name (
    artist_credit integer NOT NULL,
    "position" smallint NOT NULL,
    artist integer NOT NULL,
    name character varying NOT NULL,
    join_phrase text DEFAULT ''::text NOT NULL
);


ALTER TABLE musicbrainz.artist_credit_name OWNER TO mb;

--
-- Name: artist_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.artist_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.artist_id_seq OWNER TO mb;

--
-- Name: artist_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.artist_id_seq OWNED BY musicbrainz.artist.id;


--
-- Name: link; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.link (
    id integer NOT NULL,
    link_type integer NOT NULL,
    begin_date_year smallint,
    begin_date_month smallint,
    begin_date_day smallint,
    end_date_year smallint,
    end_date_month smallint,
    end_date_day smallint,
    attribute_count integer DEFAULT 0 NOT NULL,
    created timestamp with time zone DEFAULT now(),
    ended boolean DEFAULT false NOT NULL,
    CONSTRAINT link_ended_check CHECK (((((end_date_year IS NOT NULL) OR (end_date_month IS NOT NULL) OR (end_date_day IS NOT NULL)) AND (ended = true)) OR ((end_date_year IS NULL) AND (end_date_month IS NULL) AND (end_date_day IS NULL))))
);


ALTER TABLE musicbrainz.link OWNER TO mb;

--
-- Name: link_type; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.link_type (
    id integer NOT NULL,
    parent integer,
    child_order integer DEFAULT 0 NOT NULL,
    gid uuid NOT NULL,
    entity_type0 character varying(50) NOT NULL,
    entity_type1 character varying(50) NOT NULL,
    name character varying(255) NOT NULL,
    description text,
    link_phrase character varying(255) NOT NULL,
    reverse_link_phrase character varying(255) NOT NULL,
    long_link_phrase character varying(255) NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    is_deprecated boolean DEFAULT false NOT NULL,
    has_dates boolean DEFAULT true NOT NULL,
    entity0_cardinality smallint DEFAULT 0 NOT NULL,
    entity1_cardinality smallint DEFAULT 0 NOT NULL
);


ALTER TABLE musicbrainz.link_type OWNER TO mb;

--
-- Name: artist_tag; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.artist_tag (
    artist integer NOT NULL,
    tag integer NOT NULL,
    count integer NOT NULL,
    last_updated timestamp with time zone DEFAULT now()
);


ALTER TABLE musicbrainz.artist_tag OWNER TO mb;

--
-- Name: artist_type; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.artist_type (
    id integer NOT NULL,
    name character varying(255) NOT NULL,
    parent integer,
    child_order integer DEFAULT 0 NOT NULL,
    description text,
    gid uuid NOT NULL
);


ALTER TABLE musicbrainz.artist_type OWNER TO mb;

--
-- Name: artist_type_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.artist_type_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.artist_type_id_seq OWNER TO mb;

--
-- Name: artist_type_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.artist_type_id_seq OWNED BY musicbrainz.artist_type.id;


--
-- Name: gender; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.gender (
    id integer NOT NULL,
    name character varying(255) NOT NULL,
    parent integer,
    child_order integer DEFAULT 0 NOT NULL,
    description text,
    gid uuid NOT NULL
);


ALTER TABLE musicbrainz.gender OWNER TO mb;

--
-- Name: gender_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.gender_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.gender_id_seq OWNER TO mb;

--
-- Name: gender_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.gender_id_seq OWNED BY musicbrainz.gender.id;


--
-- Name: genre; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.genre (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    CONSTRAINT genre_edits_pending_check CHECK ((edits_pending >= 0))
);


ALTER TABLE musicbrainz.genre OWNER TO mb;

--
-- Name: genre_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.genre_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.genre_id_seq OWNER TO mb;

--
-- Name: genre_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.genre_id_seq OWNED BY musicbrainz.genre.id;


--
-- Name: isrc; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.isrc (
    id integer NOT NULL,
    recording integer NOT NULL,
    isrc character(12) NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    created timestamp with time zone DEFAULT now(),
    CONSTRAINT isrc_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT isrc_isrc_check CHECK ((isrc ~ '^[A-Z]{2}[A-Z0-9]{3}[0-9]{7}$'::text))
);


ALTER TABLE musicbrainz.isrc OWNER TO mb;

--
-- Name: isrc_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.isrc_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.isrc_id_seq OWNER TO mb;

--
-- Name: isrc_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.isrc_id_seq OWNED BY musicbrainz.isrc.id;


--
-- Name: l_artist_url; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.l_artist_url (
    id integer NOT NULL,
    link integer NOT NULL,
    entity0 integer NOT NULL,
    entity1 integer NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    link_order integer DEFAULT 0 NOT NULL,
    entity0_credit text DEFAULT ''::text NOT NULL,
    entity1_credit text DEFAULT ''::text NOT NULL,
    CONSTRAINT l_artist_url_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT l_artist_url_link_order_check CHECK ((link_order >= 0))
);


ALTER TABLE musicbrainz.l_artist_url OWNER TO mb;

--
-- Name: l_artist_url_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.l_artist_url_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.l_artist_url_id_seq OWNER TO mb;

--
-- Name: l_artist_url_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.l_artist_url_id_seq OWNED BY musicbrainz.l_artist_url.id;


--
-- Name: l_recording_url; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.l_recording_url (
    id integer NOT NULL,
    link integer NOT NULL,
    entity0 integer NOT NULL,
    entity1 integer NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    link_order integer DEFAULT 0 NOT NULL,
    entity0_credit text DEFAULT ''::text NOT NULL,
    entity1_credit text DEFAULT ''::text NOT NULL,
    CONSTRAINT l_recording_url_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT l_recording_url_link_order_check CHECK ((link_order >= 0))
);


ALTER TABLE musicbrainz.l_recording_url OWNER TO mb;

--
-- Name: l_recording_url_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.l_recording_url_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.l_recording_url_id_seq OWNER TO mb;

--
-- Name: l_recording_url_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.l_recording_url_id_seq OWNED BY musicbrainz.l_recording_url.id;


--
-- Name: l_recording_work; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.l_recording_work (
    id integer NOT NULL,
    link integer NOT NULL,
    entity0 integer NOT NULL,
    entity1 integer NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    link_order integer DEFAULT 0 NOT NULL,
    entity0_credit text DEFAULT ''::text NOT NULL,
    entity1_credit text DEFAULT ''::text NOT NULL,
    CONSTRAINT l_recording_work_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT l_recording_work_link_order_check CHECK ((link_order >= 0))
);


ALTER TABLE musicbrainz.l_recording_work OWNER TO mb;

--
-- Name: l_recording_work_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.l_recording_work_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.l_recording_work_id_seq OWNER TO mb;

--
-- Name: l_recording_work_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.l_recording_work_id_seq OWNED BY musicbrainz.l_recording_work.id;


--
-- Name: l_release_group_url; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.l_release_group_url (
    id integer NOT NULL,
    link integer NOT NULL,
    entity0 integer NOT NULL,
    entity1 integer NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    link_order integer DEFAULT 0 NOT NULL,
    entity0_credit text DEFAULT ''::text NOT NULL,
    entity1_credit text DEFAULT ''::text NOT NULL,
    CONSTRAINT l_release_group_url_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT l_release_group_url_link_order_check CHECK ((link_order >= 0))
);


ALTER TABLE musicbrainz.l_release_group_url OWNER TO mb;

--
-- Name: l_release_group_url_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.l_release_group_url_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.l_release_group_url_id_seq OWNER TO mb;

--
-- Name: l_release_group_url_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.l_release_group_url_id_seq OWNED BY musicbrainz.l_release_group_url.id;


--
-- Name: l_release_url; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.l_release_url (
    id integer NOT NULL,
    link integer NOT NULL,
    entity0 integer NOT NULL,
    entity1 integer NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    link_order integer DEFAULT 0 NOT NULL,
    entity0_credit text DEFAULT ''::text NOT NULL,
    entity1_credit text DEFAULT ''::text NOT NULL,
    CONSTRAINT l_release_url_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT l_release_url_link_order_check CHECK ((link_order >= 0))
);


ALTER TABLE musicbrainz.l_release_url OWNER TO mb;

--
-- Name: l_release_url_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.l_release_url_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.l_release_url_id_seq OWNER TO mb;

--
-- Name: l_release_url_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.l_release_url_id_seq OWNED BY musicbrainz.l_release_url.id;


--
-- Name: label; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.label (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    begin_date_year smallint,
    begin_date_month smallint,
    begin_date_day smallint,
    end_date_year smallint,
    end_date_month smallint,
    end_date_day smallint,
    label_code integer,
    type integer,
    area integer,
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    ended boolean DEFAULT false NOT NULL,
    CONSTRAINT label_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT label_ended_check CHECK (((((end_date_year IS NOT NULL) OR (end_date_month IS NOT NULL) OR (end_date_day IS NOT NULL)) AND (ended = true)) OR ((end_date_year IS NULL) AND (end_date_month IS NULL) AND (end_date_day IS NULL))))
);


ALTER TABLE musicbrainz.label OWNER TO mb;

--
-- Name: label_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.label_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.label_id_seq OWNER TO mb;

--
-- Name: label_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.label_id_seq OWNED BY musicbrainz.label.id;


--
-- Name: link_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.link_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.link_id_seq OWNER TO mb;

--
-- Name: link_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.link_id_seq OWNED BY musicbrainz.link.id;


--
-- Name: link_type_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.link_type_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.link_type_id_seq OWNER TO mb;

--
-- Name: link_type_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.link_type_id_seq OWNED BY musicbrainz.link_type.id;


--
-- Name: medium_format; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.medium_format (
    id integer NOT NULL,
    name character varying(100) NOT NULL,
    parent integer,
    child_order integer DEFAULT 0 NOT NULL,
    year smallint,
    has_discids boolean DEFAULT false NOT NULL,
    description text,
    gid uuid NOT NULL
);


ALTER TABLE musicbrainz.medium_format OWNER TO mb;

--
-- Name: medium_format_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.medium_format_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.medium_format_id_seq OWNER TO mb;

--
-- Name: medium_format_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.medium_format_id_seq OWNED BY musicbrainz.medium_format.id;


--
-- Name: medium_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.medium_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.medium_id_seq OWNER TO mb;

--
-- Name: medium_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.medium_id_seq OWNED BY musicbrainz.medium.id;


--
-- Name: track; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.track (
    id integer NOT NULL,
    gid uuid NOT NULL,
    recording integer NOT NULL,
    medium integer NOT NULL,
    "position" integer NOT NULL,
    number text NOT NULL,
    name character varying NOT NULL,
    artist_credit integer NOT NULL,
    length integer,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    is_data_track boolean DEFAULT false NOT NULL,
    CONSTRAINT track_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT track_length_check CHECK (((length IS NULL) OR (length > 0)))
);


ALTER TABLE musicbrainz.track OWNER TO mb;

--
-- Name: recording; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.recording (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    artist_credit integer NOT NULL,
    length integer,
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    video boolean DEFAULT false NOT NULL,
    CONSTRAINT recording_edits_pending_check CHECK ((edits_pending >= 0)),
    CONSTRAINT recording_length_check CHECK (((length IS NULL) OR (length > 0)))
);


ALTER TABLE musicbrainz.recording OWNER TO mb;

--
-- Name: recording_gid_redirect; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.recording_gid_redirect (
    gid uuid NOT NULL,
    new_id integer NOT NULL,
    created timestamp with time zone DEFAULT now()
);


ALTER TABLE musicbrainz.recording_gid_redirect OWNER TO mb;

--
-- Name: recording_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.recording_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.recording_id_seq OWNER TO mb;

--
-- Name: recording_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.recording_id_seq OWNED BY musicbrainz.recording.id;


--
-- Name: recording_tag; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.recording_tag (
    recording integer NOT NULL,
    tag integer NOT NULL,
    count integer NOT NULL,
    last_updated timestamp with time zone DEFAULT now()
);


ALTER TABLE musicbrainz.recording_tag OWNER TO mb;

--
-- Name: release; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    artist_credit integer NOT NULL,
    release_group integer NOT NULL,
    status integer,
    packaging integer,
    language integer,
    script integer,
    barcode character varying(255),
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    quality smallint DEFAULT '-1'::integer NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    CONSTRAINT release_edits_pending_check CHECK ((edits_pending >= 0))
);


ALTER TABLE musicbrainz.release OWNER TO mb;

--
-- Name: release_country; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_country (
    release integer NOT NULL,
    country integer NOT NULL,
    date_year smallint,
    date_month smallint,
    date_day smallint
);


ALTER TABLE musicbrainz.release_country OWNER TO mb;

--
-- Name: release_unknown_country; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_unknown_country (
    release integer NOT NULL,
    date_year smallint,
    date_month smallint,
    date_day smallint
);


ALTER TABLE musicbrainz.release_unknown_country OWNER TO mb;

--
-- Name: release_group; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_group (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    artist_credit integer NOT NULL,
    type integer,
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    CONSTRAINT release_group_edits_pending_check CHECK ((edits_pending >= 0))
);


ALTER TABLE musicbrainz.release_group OWNER TO mb;

--
-- Name: release_group_gid_redirect; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_group_gid_redirect (
    gid uuid NOT NULL,
    new_id integer NOT NULL,
    created timestamp with time zone DEFAULT now()
);


ALTER TABLE musicbrainz.release_group_gid_redirect OWNER TO mb;

--
-- Name: release_group_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.release_group_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.release_group_id_seq OWNER TO mb;

--
-- Name: release_group_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.release_group_id_seq OWNED BY musicbrainz.release_group.id;


--
-- Name: release_group_meta; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_group_meta (
    id integer NOT NULL,
    release_count integer DEFAULT 0 NOT NULL,
    first_release_date_year smallint,
    first_release_date_month smallint,
    first_release_date_day smallint,
    rating smallint,
    rating_count integer,
    CONSTRAINT release_group_meta_rating_check CHECK (((rating >= 0) AND (rating <= 100)))
);


ALTER TABLE musicbrainz.release_group_meta OWNER TO mb;

--
-- Name: release_group_primary_type; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_group_primary_type (
    id integer NOT NULL,
    name character varying(255) NOT NULL,
    parent integer,
    child_order integer DEFAULT 0 NOT NULL,
    description text,
    gid uuid NOT NULL
);


ALTER TABLE musicbrainz.release_group_primary_type OWNER TO mb;

--
-- Name: release_group_primary_type_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.release_group_primary_type_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.release_group_primary_type_id_seq OWNER TO mb;

--
-- Name: release_group_primary_type_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.release_group_primary_type_id_seq OWNED BY musicbrainz.release_group_primary_type.id;


--
-- Name: release_group_secondary_type; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_group_secondary_type (
    id integer NOT NULL,
    name text NOT NULL,
    parent integer,
    child_order integer DEFAULT 0 NOT NULL,
    description text,
    gid uuid NOT NULL
);


ALTER TABLE musicbrainz.release_group_secondary_type OWNER TO mb;

--
-- Name: release_group_secondary_type_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.release_group_secondary_type_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.release_group_secondary_type_id_seq OWNER TO mb;

--
-- Name: release_group_secondary_type_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.release_group_secondary_type_id_seq OWNED BY musicbrainz.release_group_secondary_type.id;


--
-- Name: release_group_secondary_type_join; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_group_secondary_type_join (
    release_group integer NOT NULL,
    secondary_type integer NOT NULL,
    created timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE musicbrainz.release_group_secondary_type_join OWNER TO mb;

--
-- Name: release_group_tag; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_group_tag (
    release_group integer NOT NULL,
    tag integer NOT NULL,
    count integer NOT NULL,
    last_updated timestamp with time zone DEFAULT now()
);


ALTER TABLE musicbrainz.release_group_tag OWNER TO mb;

--
-- Name: release_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.release_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.release_id_seq OWNER TO mb;

--
-- Name: release_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.release_id_seq OWNED BY musicbrainz.release.id;


--
-- Name: release_label; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.release_label (
    id integer NOT NULL,
    release integer NOT NULL,
    label integer,
    catalog_number character varying(255),
    last_updated timestamp with time zone DEFAULT now()
);


ALTER TABLE musicbrainz.release_label OWNER TO mb;

--
-- Name: release_label_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.release_label_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.release_label_id_seq OWNER TO mb;

--
-- Name: release_label_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.release_label_id_seq OWNED BY musicbrainz.release_label.id;


--
-- Name: replication_control; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.replication_control (
    id integer NOT NULL,
    current_schema_sequence integer NOT NULL,
    current_replication_sequence integer,
    last_replication_date timestamp with time zone
);


ALTER TABLE musicbrainz.replication_control OWNER TO mb;

--
-- Name: replication_control_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.replication_control_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.replication_control_id_seq OWNER TO mb;

--
-- Name: replication_control_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.replication_control_id_seq OWNED BY musicbrainz.replication_control.id;


--
-- Name: tag; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.tag (
    id integer NOT NULL,
    name character varying(255) NOT NULL,
    ref_count integer DEFAULT 0 NOT NULL
);


ALTER TABLE musicbrainz.tag OWNER TO mb;

--
-- Name: tag_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.tag_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.tag_id_seq OWNER TO mb;

--
-- Name: tag_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.tag_id_seq OWNED BY musicbrainz.tag.id;


--
-- Name: track_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.track_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.track_id_seq OWNER TO mb;

--
-- Name: track_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.track_id_seq OWNED BY musicbrainz.track.id;


--
-- Name: url; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.url (
    id integer NOT NULL,
    gid uuid NOT NULL,
    url text NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    CONSTRAINT url_edits_pending_check CHECK ((edits_pending >= 0))
);


ALTER TABLE musicbrainz.url OWNER TO mb;

--
-- Name: url_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.url_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.url_id_seq OWNER TO mb;

--
-- Name: url_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.url_id_seq OWNED BY musicbrainz.url.id;


--
-- Name: work; Type: TABLE; Schema: musicbrainz; Owner: mb
--

CREATE TABLE musicbrainz.work (
    id integer NOT NULL,
    gid uuid NOT NULL,
    name character varying NOT NULL,
    type integer,
    comment character varying(255) DEFAULT ''::character varying NOT NULL,
    edits_pending integer DEFAULT 0 NOT NULL,
    last_updated timestamp with time zone DEFAULT now(),
    CONSTRAINT work_edits_pending_check CHECK ((edits_pending >= 0))
);


ALTER TABLE musicbrainz.work OWNER TO mb;

--
-- Name: work_id_seq; Type: SEQUENCE; Schema: musicbrainz; Owner: mb
--

CREATE SEQUENCE musicbrainz.work_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE musicbrainz.work_id_seq OWNER TO mb;

--
-- Name: work_id_seq; Type: SEQUENCE OWNED BY; Schema: musicbrainz; Owner: mb
--

ALTER SEQUENCE musicbrainz.work_id_seq OWNED BY musicbrainz.work.id;


--
-- Name: area id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.area ALTER COLUMN id SET DEFAULT nextval('musicbrainz.area_id_seq'::regclass);


--
-- Name: artist id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.artist ALTER COLUMN id SET DEFAULT nextval('musicbrainz.artist_id_seq'::regclass);


--
-- Name: artist_type id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.artist_type ALTER COLUMN id SET DEFAULT nextval('musicbrainz.artist_type_id_seq'::regclass);


--
-- Name: gender id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.gender ALTER COLUMN id SET DEFAULT nextval('musicbrainz.gender_id_seq'::regclass);


--
-- Name: genre id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.genre ALTER COLUMN id SET DEFAULT nextval('musicbrainz.genre_id_seq'::regclass);


--
-- Name: isrc id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.isrc ALTER COLUMN id SET DEFAULT nextval('musicbrainz.isrc_id_seq'::regclass);


--
-- Name: l_artist_url id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_artist_url ALTER COLUMN id SET DEFAULT nextval('musicbrainz.l_artist_url_id_seq'::regclass);


--
-- Name: l_recording_url id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_recording_url ALTER COLUMN id SET DEFAULT nextval('musicbrainz.l_recording_url_id_seq'::regclass);


--
-- Name: l_recording_work id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_recording_work ALTER COLUMN id SET DEFAULT nextval('musicbrainz.l_recording_work_id_seq'::regclass);


--
-- Name: l_release_group_url id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_release_group_url ALTER COLUMN id SET DEFAULT nextval('musicbrainz.l_release_group_url_id_seq'::regclass);


--
-- Name: l_release_url id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.l_release_url ALTER COLUMN id SET DEFAULT nextval('musicbrainz.l_release_url_id_seq'::regclass);


--
-- Name: label id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.label ALTER COLUMN id SET DEFAULT nextval('musicbrainz.label_id_seq'::regclass);


--
-- Name: link id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.link ALTER COLUMN id SET DEFAULT nextval('musicbrainz.link_id_seq'::regclass);


--
-- Name: link_type id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.link_type ALTER COLUMN id SET DEFAULT nextval('musicbrainz.link_type_id_seq'::regclass);


--
-- Name: medium id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.medium ALTER COLUMN id SET DEFAULT nextval('musicbrainz.medium_id_seq'::regclass);


--
-- Name: medium_format id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.medium_format ALTER COLUMN id SET DEFAULT nextval('musicbrainz.medium_format_id_seq'::regclass);


--
-- Name: recording id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.recording ALTER COLUMN id SET DEFAULT nextval('musicbrainz.recording_id_seq'::regclass);


--
-- Name: release id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release ALTER COLUMN id SET DEFAULT nextval('musicbrainz.release_id_seq'::regclass);


--
-- Name: release_group id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group ALTER COLUMN id SET DEFAULT nextval('musicbrainz.release_group_id_seq'::regclass);


--
-- Name: release_group_primary_type id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_primary_type ALTER COLUMN id SET DEFAULT nextval('musicbrainz.release_group_primary_type_id_seq'::regclass);


--
-- Name: release_group_secondary_type id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_group_secondary_type ALTER COLUMN id SET DEFAULT nextval('musicbrainz.release_group_secondary_type_id_seq'::regclass);


--
-- Name: release_label id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.release_label ALTER COLUMN id SET DEFAULT nextval('musicbrainz.release_label_id_seq'::regclass);


--
-- Name: replication_control id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.replication_control ALTER COLUMN id SET DEFAULT nextval('musicbrainz.replication_control_id_seq'::regclass);


--
-- Name: tag id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.tag ALTER COLUMN id SET DEFAULT nextval('musicbrainz.tag_id_seq'::regclass);


--
-- Name: track id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.track ALTER COLUMN id SET DEFAULT nextval('musicbrainz.track_id_seq'::regclass);


--
-- Name: url id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.url ALTER COLUMN id SET DEFAULT nextval('musicbrainz.url_id_seq'::regclass);


--
-- Name: work id; Type: DEFAULT; Schema: musicbrainz; Owner: mb
--

ALTER TABLE ONLY musicbrainz.work ALTER COLUMN id SET DEFAULT nextval('musicbrainz.work_id_seq'::regclass);


--
-- PostgreSQL database dump complete
--

\unrestrict tCPxcOqEwKQNwluU6crVBel3oaAMa54rkqronWzReTJMLqGVfHxTeAXUS4Na7PM

