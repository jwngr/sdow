import {Link} from '@tanstack/react-router';
import React from 'react';

import {Logo} from '../common/Logo';
import linkStyles from '../common/StyledTextLink.module.css';
import styles from './Blog.module.css';
import layout from './BlogLayout.module.css';
import {BlogTitle} from './BlogTitle';
import {NewsletterSignupForm} from './NewsletterSignupForm';
import {BLOG_POSTS} from './posts/data';

const BlogPostCard: React.FC<{
  readonly id: string;
  readonly date: string;
  readonly title: string;
  readonly description: string;
}> = ({id, date, title, description}) => (
  <div className={styles.blogPostCardWrapper}>
    <Link className={linkStyles.link} to="/blog/$postId" params={{postId: id}}>
      {title}
    </Link>
    <p className={styles.blogPostDate}>{date}</p>
    <p className={styles.blogPostDescription}>{description}</p>
  </div>
);

export const Blog: React.FC = () => (
  <>
    <BlogTitle />

    <Logo />

    <div className={layout.blogWrapper}>
      <h1 className={styles.title}>
        A blog about building, maintaining, and promoting Six Degrees of Wikipedia
      </h1>

      <div className={layout.blogDivider} />
      {BLOG_POSTS.map((postInfo) => (
        <React.Fragment key={postInfo.id}>
          <BlogPostCard
            id={postInfo.id}
            date={postInfo.date}
            title={postInfo.title}
            description={postInfo.description}
          />
          <div className={layout.blogDivider} />
        </React.Fragment>
      ))}

      <NewsletterSignupForm />
    </div>
  </>
);
